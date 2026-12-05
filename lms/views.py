from django.conf import settings
from django.contrib import messages
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import JsonResponse
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db import transaction
from django.db.models import Count, Prefetch, Q
from django.core.mail import send_mail
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_GET, require_http_methods, require_POST
import logging
import secrets
from datetime import timedelta
from smtplib import SMTPException

from accounts.models import Profile
from cbt.models import CBTExam
from school_classes.models import ClassTeacher
from .access import (
    course_access_role,
    get_independent_instructor,
    get_lms_student,
    get_lms_teacher,
    offerings_for_teacher,
    open_platform_only,
    require_open_platform,
    require_lms_tenant,
    user_has_open_learning_access,
    user_is_lms_admin,
)
from .forms import (
    AssignmentSubmissionForm,
    CourseOfferingForm,
    CourseAssignmentForm,
    CourseCBTLinkForm,
    CourseDiscussionMessageForm,
    CourseLessonForm,
    CourseLiveClassForm,
    CourseModuleForm,
    CoursePostForm,
    CourseQuizForm,
    CourseQuizQuestionForm,
    GuardianAccessRequestForm,
    GuardianVerifyForm,
    IndependentCourseForm,
    IndependentRegistrationForm,
    InstructorApplicationForm,
    LearningResourceForm,
    SubmissionGradeForm,
)
from .models import (
    AssignmentSubmission,
    CourseAssignment,
    CourseCBTLink,
    CourseDiscussionMembership,
    CourseDiscussionMessage,
    CourseDiscussionThread,
    CourseEnrollment,
    CourseLesson,
    CourseLiveClass,
    CourseModule,
    CourseOffering,
    CoursePost,
    CoursePostReply,
    CourseQuiz,
    CourseQuizAnswer,
    CourseQuizAttempt,
    CourseQuizOption,
    CourseQuizQuestion,
    GuardianAccessRequest,
    GuardianWardAccess,
    IndependentInstructorProfile,
    LearningResource,
    LessonProgress,
    LiveClassAttendance,
    OpenLearningAccount,
)
from .services import sync_school_course_enrollments
from .video import create_jitsi_join_config

logger = logging.getLogger(__name__)


def _get_accessible_course(request, pk):
    tenant = getattr(request, 'tenant', None)
    courses = CourseOffering._base_manager.filter(
        owner_scope=(
            CourseOffering.SCOPE_SCHOOL
            if tenant is not None
            else CourseOffering.SCOPE_INDEPENDENT
        ),
        tenant=tenant,
    ).select_related(
        'class_subject__school_class',
        'class_subject__subject',
        'term',
        'independent_instructor__user',
    )
    course = get_object_or_404(courses, pk=pk)
    role = course_access_role(request, course, tenant)
    if role is None:
        raise PermissionDenied('You do not have access to this course.')
    return course, role


def _course_content_context(course, role, request):
    can_manage = role in ('administrator', 'teacher', 'instructor')
    lessons = CourseLesson._base_manager.filter(course=course)
    resources = LearningResource._base_manager.filter(course=course)
    assignments = CourseAssignment._base_manager.filter(course=course)
    quizzes = CourseQuiz._base_manager.filter(course=course)
    posts = CoursePost._base_manager.filter(
        course=course,
        post_type=CoursePost.TYPE_ANNOUNCEMENT,
    )
    live_classes = CourseLiveClass._base_manager.filter(course=course)
    cbt_links = CourseCBTLink._base_manager.filter(course=course)
    modules = CourseModule._base_manager.filter(course=course)
    if not can_manage:
        lessons = lessons.filter(is_published=True, module__is_published=True)
        assignments = assignments.filter(is_published=True)
        quizzes = quizzes.filter(is_published=True)
        posts = posts.filter(is_published=True)
        live_classes = live_classes.exclude(status=CourseLiveClass.STATUS_CANCELLED)
        cbt_links = cbt_links.filter(
            course_exam__is_active=True,
            course_exam__is_published=True,
        )
    modules = modules.prefetch_related(
        Prefetch(
            'lessons',
            queryset=lessons.prefetch_related(
                Prefetch('resources', queryset=resources),
            ),
        ),
    )
    modules = modules.filter(is_published=True) if not can_manage else modules
    progress_user = request.user if role in ('student', 'learner') else None
    if role == 'guardian':
        from students.portal_access import get_portal_student

        ward = get_portal_student(request)
        progress_user = ward.user if ward and ward.user_id else None
    discussion_thread = CourseDiscussionThread._base_manager.filter(course=course).first()
    unread_discussion_count = 0
    if discussion_thread:
        membership = CourseDiscussionMembership._base_manager.filter(
            thread=discussion_thread,
            user=request.user,
        ).first()
        if membership and membership.last_read_at:
            unread_discussion_count = CourseDiscussionMessage._base_manager.filter(
                thread=discussion_thread,
                created_at__gt=membership.last_read_at,
            ).exclude(sender=request.user).count()
    completed_lesson_ids = set()
    if progress_user:
        completed_lesson_ids = set(
            LessonProgress._base_manager.filter(
                course=course,
                user=progress_user,
                lesson__in=lessons,
            ).values_list('lesson_id', flat=True)
        )
    lesson_total = lessons.count() if progress_user else 0
    progress_rows = []
    if can_manage:
        progress_total = CourseLesson._base_manager.filter(
            course=course,
            is_published=True,
            module__is_published=True,
        ).count()
        enrollments = CourseEnrollment._base_manager.filter(
            course=course,
            status=CourseEnrollment.STATUS_ACTIVE,
        ).select_related('user', 'student').annotate(
            completed_count=Count(
                'user__lms_lesson_progress',
                filter=Q(
                    user__lms_lesson_progress__course=course,
                    user__lms_lesson_progress__lesson__is_published=True,
                    user__lms_lesson_progress__lesson__module__is_published=True,
                ),
                distinct=True,
            ),
        )
        progress_rows = [
            {
                'enrollment': enrollment,
                'completed': enrollment.completed_count,
                'total': progress_total,
                'percent': round(enrollment.completed_count * 100 / progress_total) if progress_total else 0,
            }
            for enrollment in enrollments
        ]
    return {
        'modules': modules,
        'assignments': assignments.select_related('module'),
        'quizzes': quizzes,
        'posts': posts,
        'discussion_thread': discussion_thread,
        'unread_discussion_count': unread_discussion_count,
        'live_classes': live_classes,
        'cbt_links': cbt_links.select_related('course_exam'),
        'can_manage': can_manage,
        'is_learner': role in ('student', 'learner'),
        'is_guardian': role == 'guardian',
        'access_role': role,
        'completed_lesson_ids': completed_lesson_ids,
        'lesson_progress_percent': (
            round(len(completed_lesson_ids) * 100 / lesson_total)
            if lesson_total
            else 0
        ),
        'progress_rows': progress_rows,
    }


def _require_course_manager(role):
    if role not in ('administrator', 'teacher', 'instructor'):
        raise PermissionDenied('Only this course’s teacher or owner can manage its learning activities.')


def _course_resource_form_response(request, course, form, title):
    return render(request, 'lms/resource_form.html', {
        'course': course,
        'form': form,
        'page_title': title,
    })


def _course_queryset(tenant):
    return CourseOffering.objects.filter(tenant=tenant).select_related(
        'class_subject__school_class',
        'class_subject__subject',
        'term',
    )


def _course_list_for_user(request, tenant):
    courses = _course_queryset(tenant)
    if user_is_lms_admin(request.user, tenant):
        return courses, 'Administrator'

    teacher = get_lms_teacher(request.user, tenant)
    if teacher:
        return offerings_for_teacher(courses, teacher, tenant), 'Teacher'

    student = get_lms_student(request.user, tenant)
    from students.portal_access import get_portal_student, is_guardian_portal_request

    portal_student = get_portal_student(request)
    guardian_view = bool(portal_student and is_guardian_portal_request(request, portal_student))
    if guardian_view:
        student = portal_student
    if student and student.student_class_id:
        return courses.filter(
            is_published=True,
            class_subject__school_class_id=student.student_class_id,
            enrollments__user_id=student.user_id,
            enrollments__student=student,
            enrollments__status=CourseEnrollment.STATUS_ACTIVE,
        ), 'Guardian' if guardian_view else 'Student'

    raise PermissionDenied('You do not have access to Learning Management.')


def course_list(request):
    if not getattr(request, 'tenant', None):
        return redirect('lms:marketplace')
    if not request.user.is_authenticated:
        from django.contrib.auth.views import redirect_to_login

        return redirect_to_login(request.get_full_path())
    tenant = require_lms_tenant(request)
    courses, role = _course_list_for_user(request, tenant)
    can_create_course = role == 'Teacher' and ClassTeacher.objects.filter(
        tenant=tenant,
        teacher__user=request.user,
        is_active=True,
    ).exists()
    return render(request, 'lms/course_list.html', {
        'courses': courses,
        'role': role,
        'can_manage': role == 'Administrator',
        'can_create_course': can_create_course,
    })


@login_required
def course_manage(request):
    tenant = require_lms_tenant(request)
    if not user_is_lms_admin(request.user, tenant):
        raise PermissionDenied('Only this school’s administrator can manage course offerings.')

    return render(request, 'lms/course_list.html', {
        'courses': _course_queryset(tenant),
        'role': 'Administrator',
        'can_manage': True,
    })


@login_required
def course_create(request):
    tenant = require_lms_tenant(request)
    is_admin = user_is_lms_admin(request.user, tenant)
    teacher = None if is_admin else get_lms_teacher(request.user, tenant)
    if not is_admin and (
        teacher is None
        or not ClassTeacher.objects.filter(
            tenant=tenant,
            teacher=teacher,
            is_active=True,
        ).exists()
    ):
        raise PermissionDenied(
            'Only a school administrator or an assigned teacher can create a course offering.',
        )

    form = CourseOfferingForm(
        request.POST or None,
        tenant=tenant,
        teacher=teacher,
    )
    if request.method == 'POST' and form.is_valid():
        course = form.save(commit=False)
        course.tenant = tenant
        course.created_by = request.user
        course.save()
        sync_school_course_enrollments(course)
        messages.success(request, 'Course offering created.')
        return redirect('lms:course_manage' if is_admin else 'lms:course_list')

    return render(request, 'lms/course_form.html', {
        'form': form,
        'page_title': (
            'Create course offering'
            if is_admin
            else 'Create a course for your teaching assignment'
        ),
        'cancel_url': reverse(
            'lms:course_manage' if is_admin else 'lms:course_list',
        ),
    })


@login_required
def course_edit(request, pk):
    tenant = require_lms_tenant(request)
    if not user_is_lms_admin(request.user, tenant):
        raise PermissionDenied('Only this school’s administrator can edit course offerings.')

    course = get_object_or_404(_course_queryset(tenant), pk=pk)
    form = CourseOfferingForm(
        request.POST or None,
        instance=course,
        tenant=tenant,
    )
    if request.method == 'POST' and form.is_valid():
        course = form.save()
        sync_school_course_enrollments(course)
        messages.success(request, 'Course offering updated.')
        return redirect('lms:course_manage')

    return render(request, 'lms/course_form.html', {
        'form': form,
        'page_title': 'Edit course offering',
        'course': course,
        'cancel_url': reverse('lms:course_manage'),
    })


def course_detail(request, pk):
    if (
        request.resolver_match
        and request.resolver_match.url_name == 'open_course_detail'
    ):
        response = require_open_platform(request)
        if response is not None:
            return response
    tenant = getattr(request, 'tenant', None)
    if tenant is None:
        require_open_platform(request)
        public_courses = CourseOffering._base_manager.filter(
            owner_scope=CourseOffering.SCOPE_INDEPENDENT,
            tenant__isnull=True,
            is_published=True,
            independent_instructor__verification_status=IndependentInstructorProfile.STATUS_APPROVED,
        )
        course = public_courses.filter(pk=pk).select_related(
            'independent_instructor__user',
        ).first()
        if course is None and request.user.is_authenticated:
            course = CourseOffering._base_manager.filter(
                owner_scope=CourseOffering.SCOPE_INDEPENDENT,
                tenant__isnull=True,
                independent_instructor__user=request.user,
                pk=pk,
            ).select_related('independent_instructor__user').first()
        if course is None:
            raise PermissionDenied('This course is not available.')
        enrollment = None
        if request.user.is_authenticated:
            enrollment = CourseEnrollment.objects.filter(
                course=course,
                user=request.user,
                tenant__isnull=True,
            ).first()
        role = course_access_role(request, course, None)
        context = {
            'course': course,
            'enrollment': enrollment,
            'access_role': role,
            'can_view_content': role in ('instructor', 'learner'),
            'can_enroll': (
                request.user.is_authenticated
                and user_has_open_learning_access(request.user)
                and (enrollment is None or enrollment.status == CourseEnrollment.STATUS_WITHDRAWN)
            ),
        }
        if role:
            context.update(_course_content_context(course, role, request))
        return render(request, 'lms/open_course_detail.html', context)

    if not request.user.is_authenticated:
        from django.contrib.auth.views import redirect_to_login

        return redirect_to_login(request.get_full_path())

    tenant = require_lms_tenant(request)
    courses, role = _course_list_for_user(request, tenant)
    course = get_object_or_404(courses, pk=pk)
    access_role = course_access_role(request, course, tenant)
    assigned_teachers = ClassTeacher.objects.filter(
        tenant=tenant,
        school_class=course.class_subject.school_class,
        subject=course.class_subject.subject,
        is_active=True,
        teacher__tenant=tenant,
    ).select_related('teacher__user')
    context = {
        'course': course,
        'role': role,
        'assigned_teachers': assigned_teachers,
        'class_student_count': course.class_subject.school_class.students.filter(
            tenant=tenant,
            status='active',
        ).count(),
        'edit_url': reverse('lms:course_edit', args=[course.pk]) if role == 'Administrator' else None,
    }
    context.update(_course_content_context(course, access_role, request))
    return render(request, 'lms/course_detail.html', context)


@login_required
@require_POST
def mark_lesson_complete(request, course_pk, lesson_pk):
    course, role = _get_accessible_course(request, course_pk)
    if role not in ('student', 'learner'):
        raise PermissionDenied('Only enrolled learners can update lesson progress.')
    lesson = get_object_or_404(
        CourseLesson._base_manager.filter(
            course=course,
            module__is_published=True,
            is_published=True,
        ),
        pk=lesson_pk,
    )
    LessonProgress._base_manager.get_or_create(
        course=course,
        lesson=lesson,
        user=request.user,
        defaults={'tenant': course.tenant},
    )
    messages.success(request, 'Lesson marked complete.')
    return redirect('lms:course_detail' if course.owner_scope == CourseOffering.SCOPE_SCHOOL else 'lms:open_course_detail', pk=course.pk)


@open_platform_only
def marketplace(request):
    require_open_platform(request)
    courses = CourseOffering.objects.filter(
        owner_scope=CourseOffering.SCOPE_INDEPENDENT,
        tenant__isnull=True,
        is_published=True,
        independent_instructor__verification_status=IndependentInstructorProfile.STATUS_APPROVED,
    ).select_related('independent_instructor__user').order_by('-created_at')
    return render(request, 'lms/marketplace.html', {'courses': courses})


@login_required
def module_form(request, course_pk, module_pk=None):
    course, role = _get_accessible_course(request, course_pk)
    _require_course_manager(role)
    module = None
    if module_pk is not None:
        module = get_object_or_404(
            CourseModule._base_manager.filter(course=course),
            pk=module_pk,
        )
    form = CourseModuleForm(request.POST or None, instance=module, course=course)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Course module saved.')
        return redirect('lms:course_detail' if course.owner_scope == CourseOffering.SCOPE_SCHOOL else 'lms:open_course_detail', pk=course.pk)
    return _course_resource_form_response(request, course, form, 'Course module')


@login_required
def lesson_form(request, course_pk, lesson_pk=None):
    course, role = _get_accessible_course(request, course_pk)
    _require_course_manager(role)
    lesson = None
    if lesson_pk is not None:
        lesson = get_object_or_404(
            CourseLesson._base_manager.filter(course=course),
            pk=lesson_pk,
        )
    form = CourseLessonForm(request.POST or None, instance=lesson, course=course)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Lesson saved.')
        return redirect('lms:course_detail' if course.owner_scope == CourseOffering.SCOPE_SCHOOL else 'lms:open_course_detail', pk=course.pk)
    return _course_resource_form_response(request, course, form, 'Course lesson')


@login_required
def resource_form(request, course_pk, resource_pk=None):
    course, role = _get_accessible_course(request, course_pk)
    _require_course_manager(role)
    resource = None
    if resource_pk is not None:
        resource = get_object_or_404(
            LearningResource._base_manager.filter(course=course),
            pk=resource_pk,
        )
    form = LearningResourceForm(
        request.POST or None,
        request.FILES or None,
        instance=resource,
        course=course,
    )
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Learning resource saved.')
        return redirect('lms:course_detail' if course.owner_scope == CourseOffering.SCOPE_SCHOOL else 'lms:open_course_detail', pk=course.pk)
    return _course_resource_form_response(request, course, form, 'Learning resource')


@login_required
def assignment_form(request, course_pk, assignment_pk=None):
    course, role = _get_accessible_course(request, course_pk)
    _require_course_manager(role)
    assignment = None
    if assignment_pk is not None:
        assignment = get_object_or_404(
            CourseAssignment._base_manager.filter(course=course),
            pk=assignment_pk,
        )
    form = CourseAssignmentForm(request.POST or None, instance=assignment, course=course)
    if request.method == 'POST' and form.is_valid():
        assignment = form.save(commit=False)
        assignment.created_by = assignment.created_by or request.user
        assignment.save()
        messages.success(request, 'Assignment saved.')
        return redirect('lms:course_detail' if course.owner_scope == CourseOffering.SCOPE_SCHOOL else 'lms:open_course_detail', pk=course.pk)
    return _course_resource_form_response(request, course, form, 'Course assignment')


@login_required
def assignment_detail(request, course_pk, assignment_pk):
    course, role = _get_accessible_course(request, course_pk)
    assignment = get_object_or_404(
        CourseAssignment._base_manager.filter(course=course),
        pk=assignment_pk,
    )
    is_manager = role in ('administrator', 'teacher', 'instructor')
    if not is_manager and not assignment.is_published:
        raise PermissionDenied('This assignment is not published.')

    if role == 'guardian':
        from students.portal_access import get_portal_student

        ward = get_portal_student(request)
        submission = AssignmentSubmission._base_manager.filter(
            assignment=assignment,
            user_id=ward.user_id if ward else None,
            course=course,
        ).first()
        return render(request, 'lms/assignment_detail.html', {
            'course': course,
            'assignment': assignment,
            'submission': submission,
            'is_manager': False,
            'is_guardian': True,
            'is_late': bool(assignment.due_at and timezone.now() > assignment.due_at),
        })

    if is_manager:
        submissions = AssignmentSubmission._base_manager.filter(
            assignment=assignment,
            course=course,
        ).select_related('user', 'graded_by').order_by('-submitted_at')
        return render(request, 'lms/assignment_detail.html', {
            'course': course,
            'assignment': assignment,
            'submissions': submissions,
            'is_manager': True,
        })

    submission = AssignmentSubmission._base_manager.filter(
        assignment=assignment,
        user=request.user,
        course=course,
    ).first()
    form = AssignmentSubmissionForm(
        request.POST or None,
        request.FILES or None,
        instance=submission,
        assignment=assignment,
        user=request.user,
    )
    if request.method == 'POST':
        if submission and submission.graded_at:
            raise PermissionDenied('A graded submission can no longer be changed.')
        if form.is_valid():
            form.save()
            messages.success(request, 'Your assignment submission was saved.')
            return redirect('lms:assignment_detail', course_pk=course.pk, assignment_pk=assignment.pk)
    return render(request, 'lms/assignment_detail.html', {
        'course': course,
        'assignment': assignment,
        'submission': submission,
        'form': form,
        'is_manager': False,
        'is_late': bool(assignment.due_at and timezone.now() > assignment.due_at),
    })


@login_required
def download_learning_resource(request, course_pk, resource_pk):
    course, role = _get_accessible_course(request, course_pk)
    resource = get_object_or_404(
        LearningResource._base_manager.filter(course=course),
        pk=resource_pk,
    )
    if role not in ('administrator', 'teacher', 'instructor') and (
        not resource.lesson.is_published or not resource.lesson.module.is_published
    ):
        raise PermissionDenied('This resource is not published.')
    if not resource.file:
        raise PermissionDenied('This resource does not have an uploaded file.')
    return redirect(resource.file.url)


@login_required
def download_submission_attachment(request, course_pk, submission_pk):
    course, role = _get_accessible_course(request, course_pk)
    submission = get_object_or_404(
        AssignmentSubmission._base_manager.filter(course=course),
        pk=submission_pk,
    )
    if role in ('student', 'learner') and submission.user_id != request.user.pk:
        raise PermissionDenied('You can only access your own submission.')
    if role == 'guardian':
        from students.portal_access import get_portal_student

        ward = get_portal_student(request)
        if not ward or submission.user_id != ward.user_id:
            raise PermissionDenied('This submission does not belong to the selected ward.')
    if role not in ('administrator', 'teacher', 'instructor', 'student', 'learner', 'guardian'):
        raise PermissionDenied('You cannot access this submission.')
    if not submission.attachment:
        raise PermissionDenied('This submission does not have an uploaded file.')
    return redirect(submission.attachment.url)


def _record_live_class_attendance(course, live_class, user):
    joined_at = timezone.now()
    attendance, created = LiveClassAttendance._base_manager.get_or_create(
        live_class=live_class,
        course=course,
        user=user,
        defaults={
            'tenant': course.tenant,
            'status': LiveClassAttendance.STATUS_PRESENT,
            'first_joined_at': joined_at,
            'last_joined_at': joined_at,
        },
    )
    if not created:
        attendance.status = LiveClassAttendance.STATUS_PRESENT
        if attendance.join_count == 0:
            attendance.first_joined_at = joined_at
        attendance.last_joined_at = joined_at
        attendance.join_count += 1
        attendance.save()


@login_required
def grade_submission(request, course_pk, submission_pk):
    course, role = _get_accessible_course(request, course_pk)
    _require_course_manager(role)
    submission = get_object_or_404(
        AssignmentSubmission._base_manager.filter(course=course).select_related('assignment'),
        pk=submission_pk,
    )
    form = SubmissionGradeForm(request.POST or None, submission=submission)
    if request.method == 'POST' and form.is_valid():
        submission = form.save(commit=False)
        submission.graded_by = request.user
        submission.graded_at = timezone.now()
        submission.save()
        messages.success(request, 'Submission graded.')
        return redirect('lms:assignment_detail', course_pk=course.pk, assignment_pk=submission.assignment_id)
    return render(request, 'lms/grade_submission.html', {
        'course': course,
        'submission': submission,
        'form': form,
    })


@login_required
def post_create(request, course_pk, post_type):
    course, role = _get_accessible_course(request, course_pk)
    if post_type not in (CoursePost.TYPE_ANNOUNCEMENT, CoursePost.TYPE_DISCUSSION):
        raise PermissionDenied('Choose a valid course post type.')
    if post_type == CoursePost.TYPE_DISCUSSION:
        return redirect('lms:course_discussion', course_pk=course.pk)
    if post_type == CoursePost.TYPE_ANNOUNCEMENT:
        _require_course_manager(role)
    form = CoursePostForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        post = form.save(commit=False)
        post.course = course
        post.tenant = course.tenant
        post.author = request.user
        post.post_type = post_type
        if role not in ('administrator', 'teacher', 'instructor'):
            post.is_published = True
            post.is_pinned = False
        post.save()
        messages.success(request, 'Course post published.')
        return redirect(
            'lms:course_detail' if course.owner_scope == CourseOffering.SCOPE_SCHOOL else 'lms:open_course_detail',
            pk=course.pk,
        )
    return _course_resource_form_response(request, course, form, 'Course announcement')


@login_required
def course_post_detail(request, course_pk, post_pk):
    course, role = _get_accessible_course(request, course_pk)
    post = get_object_or_404(
        CoursePost._base_manager.filter(course=course),
        pk=post_pk,
    )
    if post.post_type == CoursePost.TYPE_DISCUSSION:
        return redirect('lms:course_discussion', course_pk=course.pk)
    if not post.is_published and role not in ('administrator', 'teacher', 'instructor'):
        raise PermissionDenied('This post is not published.')
    if post.post_type == CoursePost.TYPE_ANNOUNCEMENT:
        return redirect(
            'lms:course_detail' if course.owner_scope == CourseOffering.SCOPE_SCHOOL else 'lms:open_course_detail',
            pk=course.pk,
        )
    raise PermissionDenied('Only announcements are available at this address.')


@login_required
@require_http_methods(['GET', 'POST'])
def course_discussion(request, course_pk):
    course, role = _get_accessible_course(request, course_pk)
    if request.method == 'POST' and role == 'guardian':
        raise PermissionDenied('Guardian access is read-only.')
    thread, membership = _get_course_discussion_membership(course, request.user)
    form = CourseDiscussionMessageForm(
        request.POST or None,
        request.FILES or None,
        course=course,
        thread=thread,
        sender=request.user,
    )
    if request.method == 'POST':
        if form.is_valid():
            with transaction.atomic():
                message = form.save()
                thread.save(update_fields=['updated_at'])
                membership.last_read_at = message.created_at
                membership.save(update_fields=['last_read_at'])
            return redirect('lms:course_discussion', course_pk=course.pk)

    membership.last_read_at = timezone.now()
    membership.save(update_fields=['last_read_at'])
    chat_messages = list(
        CourseDiscussionMessage._base_manager.filter(
            thread=thread,
        ).select_related('sender')
    )
    memberships = list(
        CourseDiscussionMembership._base_manager.filter(
            thread=thread,
        ).select_related('user').order_by('joined_at')
    )
    recipients = [item for item in memberships if item.user_id != request.user.id]
    for message in chat_messages:
        message.delivery_status = _course_discussion_delivery_status(message, recipients)
    return render(request, 'lms/course_discussion.html', {
        'course': course,
        'thread': thread,
        'chat_messages': chat_messages,
        'memberships': memberships,
        'form': form,
        'is_guardian': role == 'guardian',
    })


def _get_course_discussion_membership(course, user):
    thread, _ = CourseDiscussionThread._base_manager.get_or_create(
        course=course,
        defaults={
            'tenant': course.tenant,
            'created_by': user,
        },
    )
    membership, _ = CourseDiscussionMembership._base_manager.get_or_create(
        thread=thread,
        user=user,
        defaults={
            'course': course,
            'tenant': course.tenant,
        },
    )
    return thread, membership


def _course_discussion_delivery_status(message, recipients):
    if not recipients:
        return 'sent'
    read_count = sum(
        1 for membership in recipients
        if membership.last_read_at and membership.last_read_at >= message.created_at
    )
    if read_count == len(recipients):
        return 'read'
    return 'delivered' if read_count else 'sent'


def _serialize_course_discussion_message(message):
    thread_memberships = list(
        CourseDiscussionMembership._base_manager.filter(
            thread_id=message.thread_id,
        ).only('user_id', 'last_read_at')
    )
    recipients = [
        membership for membership in thread_memberships
        if membership.user_id != message.sender_id
    ]
    attachment_url = (
        message.attachment.url
        if message.attachment and not message.is_deleted
        else None
    )
    return {
        'id': message.pk,
        'sender_id': message.sender_id,
        'sender': (
            message.sender.get_full_name() or message.sender.username
            if message.sender_id else 'Former participant'
        ),
        'content': message.content,
        'created_at': timezone.localtime(message.created_at).strftime('%b %d, %Y %H:%M'),
        'created_at_iso': message.created_at.isoformat(),
        'updated_at': message.updated_at.isoformat(),
        'attachment_url': attachment_url,
        'attachment_name': (
            message.attachment.name.rsplit('/', 1)[-1]
            if message.attachment and not message.is_deleted
            else None
        ),
        'is_pinned': message.is_pinned,
        'is_deleted': message.is_deleted,
        'status': _course_discussion_delivery_status(message, recipients),
    }


@login_required
@require_POST
def send_course_discussion_message(request, course_pk):
    course, role = _get_accessible_course(request, course_pk)
    if role == 'guardian':
        raise PermissionDenied('Guardian access is read-only.')
    thread, membership = _get_course_discussion_membership(course, request.user)
    form = CourseDiscussionMessageForm(
        request.POST,
        request.FILES,
        course=course,
        thread=thread,
        sender=request.user,
    )
    if not form.is_valid():
        return JsonResponse({
            'success': False,
            'error': form.errors.as_text(),
        }, status=400)
    with transaction.atomic():
        message = form.save()
        thread.save(update_fields=['updated_at'])
        membership.last_read_at = message.created_at
        membership.save(update_fields=['last_read_at'])
    return JsonResponse({
        'success': True,
        'message': _serialize_course_discussion_message(message),
        'server_time': timezone.now().isoformat(),
    })


@login_required
@require_GET
def fetch_course_discussion_messages(request, course_pk):
    course, _ = _get_accessible_course(request, course_pk)
    thread, membership = _get_course_discussion_membership(course, request.user)
    poll_started_at = timezone.now()
    try:
        since_id = int(request.GET.get('since_id', '0'))
        if since_id < 0:
            raise ValueError
    except ValueError:
        return JsonResponse({'success': False, 'error': 'Invalid message cursor.'}, status=400)
    updated_since_value = request.GET.get('updated_since')
    updated_since = parse_datetime(updated_since_value) if updated_since_value else None
    if updated_since_value and updated_since is None:
        return JsonResponse({'success': False, 'error': 'Invalid update cursor.'}, status=400)
    if updated_since and timezone.is_naive(updated_since):
        updated_since = timezone.make_aware(updated_since, timezone.get_current_timezone())

    messages = CourseDiscussionMessage._base_manager.filter(thread=thread)
    if updated_since:
        messages = messages.filter(
            Q(pk__gt=since_id) | Q(updated_at__gte=updated_since)
        )
    else:
        messages = messages.filter(pk__gt=since_id)
    membership.last_read_at = timezone.now()
    membership.save(update_fields=['last_read_at'])
    return JsonResponse({
        'success': True,
        'messages': [
            _serialize_course_discussion_message(message)
            for message in messages.select_related('sender').order_by('created_at', 'pk')
        ],
        'server_time': poll_started_at.isoformat(),
    })


def _discussion_presence_key(thread_id, user_id):
    return f'lms:course-discussion:{thread_id}:presence:{user_id}'


@login_required
@require_POST
def sync_course_discussion_presence(request, course_pk):
    course, role = _get_accessible_course(request, course_pk)
    thread, _ = _get_course_discussion_membership(course, request.user)
    now = timezone.now()
    is_typing = request.POST.get('typing') == 'true' and role != 'guardian'
    cache.set(_discussion_presence_key(thread.pk, request.user.pk), {
        'last_seen': now.timestamp(),
        'typing_until': now.timestamp() + 3 if is_typing else 0,
    }, timeout=15)
    online_count = 0
    typing_names = []
    for membership in CourseDiscussionMembership._base_manager.filter(
        thread=thread,
    ).select_related('user'):
        state = cache.get(_discussion_presence_key(thread.pk, membership.user_id))
        if not state or now.timestamp() - state.get('last_seen', 0) > 10:
            continue
        online_count += 1
        if (
            membership.user_id != request.user.pk
            and state.get('typing_until', 0) >= now.timestamp()
        ):
            typing_names.append(
                membership.user.get_full_name() or membership.user.username
            )
    return JsonResponse({
        'success': True,
        'online_count': online_count,
        'typing_names': typing_names,
    })


@login_required
@require_POST
def edit_course_discussion_message(request, course_pk, message_pk):
    course, role = _get_accessible_course(request, course_pk)
    if role == 'guardian':
        raise PermissionDenied('Guardian access is read-only.')
    message = get_object_or_404(
        CourseDiscussionMessage._base_manager.filter(
            course=course,
            thread__course=course,
        ),
        pk=message_pk,
    )
    if message.sender_id != request.user.pk:
        raise PermissionDenied('You can only edit your own messages.')
    if message.is_deleted:
        return JsonResponse({'success': False, 'error': 'Deleted messages cannot be edited.'}, status=400)
    content = request.POST.get('content', '').strip()
    if not content:
        return JsonResponse({'success': False, 'error': 'Message text cannot be empty.'}, status=400)
    message.content = content
    message.save(update_fields=['content', 'updated_at'])
    message.thread.save(update_fields=['updated_at'])
    return JsonResponse({
        'success': True,
        'message': _serialize_course_discussion_message(message),
        'server_time': timezone.now().isoformat(),
    })


@login_required
@require_POST
def delete_course_discussion_message(request, course_pk, message_pk):
    course, role = _get_accessible_course(request, course_pk)
    if role == 'guardian':
        raise PermissionDenied('Guardian access is read-only.')
    message = get_object_or_404(
        CourseDiscussionMessage._base_manager.filter(
            course=course,
            thread__course=course,
        ),
        pk=message_pk,
    )
    if message.sender_id != request.user.pk:
        raise PermissionDenied('You can only delete your own messages.')
    if not message.is_deleted:
        if message.attachment:
            message.attachment.delete(save=False)
        message.content = ''
        message.is_deleted = True
        message.save(update_fields=['content', 'attachment', 'is_deleted', 'updated_at'])
        message.thread.save(update_fields=['updated_at'])
    return JsonResponse({
        'success': True,
        'message': _serialize_course_discussion_message(message),
        'server_time': timezone.now().isoformat(),
    })


@login_required
def live_class_form(request, course_pk, live_class_pk=None):
    course, role = _get_accessible_course(request, course_pk)
    _require_course_manager(role)
    live_class = None
    if live_class_pk is not None:
        live_class = get_object_or_404(
            CourseLiveClass._base_manager.filter(course=course),
            pk=live_class_pk,
        )
    form = CourseLiveClassForm(request.POST or None, instance=live_class)
    if request.method == 'POST' and form.is_valid():
        live_class = form.save(commit=False)
        live_class.course = course
        live_class.tenant = course.tenant
        live_class.created_by = live_class.created_by or request.user
        live_class.save()
        if live_class_pk is None:
            CoursePost.objects.create(
                course=course,
                tenant=course.tenant,
                author=request.user,
                post_type=CoursePost.TYPE_ANNOUNCEMENT,
                title=f'Live class scheduled: {live_class.title}',
                body=f'{live_class.starts_at:%b %d, %Y %H:%M} – {live_class.ends_at:%H:%M}.',
                is_published=True,
            )
        messages.success(request, 'Virtual class schedule saved.')
        return redirect('lms:live_class_list', course_pk=course.pk)
    return _course_resource_form_response(request, course, form, 'Schedule virtual class')


@login_required
def live_class_list(request, course_pk):
    course, role = _get_accessible_course(request, course_pk)
    live_classes = CourseLiveClass._base_manager.filter(course=course)
    if role not in ('administrator', 'teacher', 'instructor'):
        live_classes = live_classes.exclude(status=CourseLiveClass.STATUS_CANCELLED)
    live_classes = list(live_classes.prefetch_related('attendance'))
    enrollments = list(CourseEnrollment._base_manager.filter(
        course=course,
        status=CourseEnrollment.STATUS_ACTIVE,
    ).select_related('user', 'student'))
    for live_class in live_classes:
        attendance_by_user = {
            record.user_id: record
            for record in live_class.attendance.all()
        }
        live_class.attendance_rows = [
            {
                'enrollment': enrollment,
                'record': attendance_by_user.get(enrollment.user_id),
            }
            for enrollment in enrollments
        ]
    return render(request, 'lms/live_class_list.html', {
        'course': course,
        'live_classes': live_classes,
        'can_manage': role in ('administrator', 'teacher', 'instructor'),
        'can_participate': role in ('student', 'learner'),
        'video_classroom_configured': settings.LMS_JITSI_CONFIGURED,
    })


@login_required
@require_POST
def join_live_class(request, course_pk, live_class_pk):
    course, role = _get_accessible_course(request, course_pk)
    is_manager = role in ('administrator', 'teacher', 'instructor')
    if role not in ('student', 'learner') and not is_manager:
        raise PermissionDenied('Only enrolled learners and course managers can join a meeting.')
    live_class = get_object_or_404(
        CourseLiveClass._base_manager.filter(
            course=course,
            status=CourseLiveClass.STATUS_SCHEDULED,
        ),
        pk=live_class_pk,
    )
    now = timezone.now()
    if now > live_class.ends_at or now < live_class.starts_at - timedelta(minutes=15):
        raise PermissionDenied('This virtual class is not open for joining.')
    video_config = None
    if live_class.meeting_mode == CourseLiveClass.MODE_PORTAL:
        try:
            video_config = create_jitsi_join_config(live_class, request.user, is_manager)
        except ImproperlyConfigured as exc:
            return render(request, 'lms/live_class_join.html', {
                'course': course,
                'live_class': live_class,
                'video_config': None,
                'is_manager': is_manager,
                'configuration_error': str(exc),
            })
    if role in ('student', 'learner') and live_class.meeting_mode == CourseLiveClass.MODE_EXTERNAL:
        _record_live_class_attendance(course, live_class, request.user)
    return render(request, 'lms/live_class_join.html', {
        'course': course,
        'live_class': live_class,
        'video_config': video_config,
        'is_manager': is_manager,
        'checkin_url': reverse(
            'lms:live_class_checkin',
            args=[course.pk, live_class.pk],
        ),
    })


@login_required
@require_POST
def live_class_checkin(request, course_pk, live_class_pk):
    course, role = _get_accessible_course(request, course_pk)
    if role not in ('student', 'learner'):
        raise PermissionDenied('Only enrolled learners can record class attendance.')
    live_class = get_object_or_404(
        CourseLiveClass._base_manager.filter(
            course=course,
            meeting_mode=CourseLiveClass.MODE_PORTAL,
            status=CourseLiveClass.STATUS_SCHEDULED,
        ),
        pk=live_class_pk,
    )
    now = timezone.now()
    if now < live_class.starts_at - timedelta(minutes=15) or now > live_class.ends_at:
        raise PermissionDenied('This virtual class is not open for attendance.')
    _record_live_class_attendance(course, live_class, request.user)
    return JsonResponse({'recorded': True})


@login_required
@require_POST
def update_live_attendance(request, course_pk, live_class_pk, enrollment_pk):
    course, role = _get_accessible_course(request, course_pk)
    _require_course_manager(role)
    live_class = get_object_or_404(
        CourseLiveClass._base_manager.filter(course=course),
        pk=live_class_pk,
    )
    enrollment = get_object_or_404(
        CourseEnrollment._base_manager.filter(
            course=course,
            status=CourseEnrollment.STATUS_ACTIVE,
        ),
        pk=enrollment_pk,
    )
    status = request.POST.get('status')
    if status not in (LiveClassAttendance.STATUS_PRESENT, LiveClassAttendance.STATUS_ABSENT):
        raise PermissionDenied('Choose a valid attendance status.')
    attendance, created = LiveClassAttendance._base_manager.get_or_create(
        course=course,
        live_class=live_class,
        user=enrollment.user,
        defaults={
            'tenant': course.tenant,
            'status': status,
            'marked_by': request.user,
            'join_count': 0 if status == LiveClassAttendance.STATUS_ABSENT else 1,
            'first_joined_at': timezone.now() if status == LiveClassAttendance.STATUS_PRESENT else None,
            'last_joined_at': timezone.now() if status == LiveClassAttendance.STATUS_PRESENT else None,
        },
    )
    if not created:
        attendance.status = status
        attendance.marked_by = request.user
        attendance.save()
    return redirect('lms:live_class_list', course_pk=course.pk)


@login_required
def cbt_link_form(request, course_pk):
    course, role = _get_accessible_course(request, course_pk)
    _require_course_manager(role)
    form = CourseCBTLinkForm(request.POST or None, course=course)
    if course.owner_scope != CourseOffering.SCOPE_SCHOOL:
        raise PermissionDenied('CBT exams are currently available only for school courses.')
    if request.method == 'POST' and form.is_valid():
        link = form.save(commit=False)
        link.course = course
        link.tenant = course.tenant
        link.created_by = request.user
        link.save()
        messages.success(request, 'CBT exam linked to the course.')
        return redirect('lms:course_detail', pk=course.pk)
    return _course_resource_form_response(request, course, form, 'Link existing CBT exam')


@login_required
def start_course_cbt(request, course_pk, link_pk):
    course, role = _get_accessible_course(request, course_pk)
    if role not in ('student', 'learner'):
        raise PermissionDenied('Only enrolled learners can start a linked course assessment.')
    link = get_object_or_404(
        CourseCBTLink._base_manager.filter(course=course),
        pk=link_pk,
    )
    exam = link.course_exam
    if (
        not exam.is_available()
        or (link.due_at and timezone.now() > link.due_at)
    ):
        raise PermissionDenied('This linked CBT exam is not currently available.')
    if exam.exam_mode == CBTExam.PRACTICE:
        return redirect('cbt:practice_exam_start', pk=exam.pk)
    return redirect('student_cbt:exam_start', pk=exam.pk)


@login_required
def quiz_form(request, course_pk, quiz_pk=None):
    course, role = _get_accessible_course(request, course_pk)
    _require_course_manager(role)
    quiz = None
    if quiz_pk is not None:
        quiz = get_object_or_404(CourseQuiz._base_manager.filter(course=course), pk=quiz_pk)
    form = CourseQuizForm(request.POST or None, instance=quiz, course=course)
    if request.method == 'POST' and form.is_valid():
        if form.cleaned_data['is_published'] and (
            quiz is None or not quiz.questions.exists()
        ):
            form.add_error('is_published', 'Add at least one question before publishing this quiz.')
            return _course_resource_form_response(request, course, form, 'Course quiz')
        quiz = form.save(commit=False)
        quiz.created_by = quiz.created_by or request.user
        quiz.save()
        messages.success(request, 'Course quiz saved.')
        return redirect('lms:quiz_detail', course_pk=course.pk, quiz_pk=quiz.pk)
    return _course_resource_form_response(request, course, form, 'Course quiz')


@login_required
def quiz_detail(request, course_pk, quiz_pk):
    course, role = _get_accessible_course(request, course_pk)
    quiz = get_object_or_404(CourseQuiz._base_manager.filter(course=course), pk=quiz_pk)
    is_manager = role in ('administrator', 'teacher', 'instructor')
    if not is_manager and not quiz.is_published:
        raise PermissionDenied('This quiz is not published.')
    attempt = None
    if not is_manager:
        attempt_user = request.user
        if role == 'guardian':
            from students.portal_access import get_portal_student

            ward = get_portal_student(request)
            attempt_user = ward.user if ward and ward.user_id else None
        attempt = (
            CourseQuizAttempt._base_manager.filter(quiz=quiz, user=attempt_user).first()
            if attempt_user
            else None
        )
    return render(request, 'lms/quiz_detail.html', {
        'course': course,
        'quiz': quiz,
        'questions': quiz.questions.prefetch_related('options'),
        'attempt': attempt,
        'is_manager': is_manager,
        'is_guardian': role == 'guardian',
        'attempts': quiz.attempts.select_related('user') if is_manager else [],
    })


@login_required
def quiz_question_create(request, course_pk, quiz_pk):
    course, role = _get_accessible_course(request, course_pk)
    _require_course_manager(role)
    quiz = get_object_or_404(CourseQuiz._base_manager.filter(course=course), pk=quiz_pk)
    form = CourseQuizQuestionForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            question = CourseQuizQuestion.objects.create(
                course=course,
                tenant=course.tenant,
                quiz=quiz,
                prompt=form.cleaned_data['prompt'],
                marks=form.cleaned_data['marks'],
                order=quiz.questions.count(),
            )
            for index, option_text in enumerate(form.cleaned_data['options']):
                CourseQuizOption.objects.create(
                    course=course,
                    tenant=course.tenant,
                    question=question,
                    text=option_text,
                    is_correct=(index + 1 == form.cleaned_data['correct_option']),
                    order=index,
                )
        messages.success(request, 'Quiz question added.')
        return redirect('lms:quiz_detail', course_pk=course.pk, quiz_pk=quiz.pk)
    return _course_resource_form_response(request, course, form, 'Add quiz question')


@login_required
def quiz_take(request, course_pk, quiz_pk):
    course, role = _get_accessible_course(request, course_pk)
    if role not in ('student', 'learner'):
        raise PermissionDenied('Only enrolled learners can take this quiz.')
    quiz = get_object_or_404(
        CourseQuiz._base_manager.filter(course=course, is_published=True),
        pk=quiz_pk,
    )
    now = timezone.now()
    if quiz.opens_at and now < quiz.opens_at:
        raise PermissionDenied('This quiz is not open yet.')
    attempt, _ = CourseQuizAttempt._base_manager.get_or_create(
        quiz=quiz,
        course=course,
        user=request.user,
        defaults={'tenant': course.tenant},
    )
    if attempt.status == CourseQuizAttempt.STATUS_SUBMITTED:
        return redirect('lms:quiz_detail', course_pk=course.pk, quiz_pk=quiz.pk)
    questions = list(quiz.questions.prefetch_related('options'))
    if not questions:
        raise PermissionDenied('This quiz does not have any questions yet.')
    time_expired = bool(
        quiz.duration_minutes
        and now >= attempt.started_at + timedelta(minutes=quiz.duration_minutes)
    )
    quiz_closed = bool(quiz.closes_at and now >= quiz.closes_at)
    if request.method == 'POST' or time_expired or quiz_closed:
        accept_answers = request.method == 'POST' and not time_expired and not quiz_closed
        total_marks = sum((question.marks for question in questions), start=0)
        score = 0
        with transaction.atomic():
            for question in questions:
                option_id = request.POST.get(f'question_{question.pk}', '') if accept_answers else ''
                option = CourseQuizOption._base_manager.filter(
                    pk=option_id,
                    question=question,
                    course=course,
                ).first() if option_id.isdigit() else None
                is_correct = bool(option and option.is_correct)
                awarded_marks = question.marks if is_correct else 0
                score += awarded_marks
                CourseQuizAnswer.objects.update_or_create(
                    attempt=attempt,
                    question=question,
                    defaults={
                        'course': course,
                        'tenant': course.tenant,
                        'selected_option': option,
                        'is_correct': is_correct,
                        'awarded_marks': awarded_marks,
                    },
                )
            attempt.score = score
            attempt.total_marks = total_marks
            attempt.status = CourseQuizAttempt.STATUS_SUBMITTED
            attempt.submitted_at = timezone.now()
            attempt.save()
        messages.success(request, 'Quiz submitted.')
        return redirect('lms:quiz_detail', course_pk=course.pk, quiz_pk=quiz.pk)
    return render(request, 'lms/quiz_take.html', {
        'course': course,
        'quiz': quiz,
        'attempt': attempt,
        'questions': questions,
    })


@open_platform_only
def independent_signup(request):
    require_open_platform(request)
    if request.user.is_authenticated:
        return redirect('lms:my_courses')

    form = IndependentRegistrationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            user = form.save()
            Profile.objects.get_or_create(user=user)
            OpenLearningAccount.objects.get_or_create(user=user)
        messages.success(request, 'Your learning account is ready. Sign in to browse courses.')
        return redirect('login')

    return render(request, 'lms/independent_signup.html', {'form': form})


@open_platform_only
@login_required
def my_courses(request):
    require_open_platform(request)
    if not user_has_open_learning_access(request.user):
        raise PermissionDenied('Your account does not have access to the open learning platform.')
    enrollments = CourseEnrollment.objects.filter(
        user=request.user,
        tenant__isnull=True,
        course__owner_scope=CourseOffering.SCOPE_INDEPENDENT,
    ).select_related('course', 'course__independent_instructor__user').order_by('-enrolled_at')
    progress_rows = []
    for enrollment in enrollments:
        total = CourseLesson._base_manager.filter(
            course=enrollment.course,
            is_published=True,
            module__is_published=True,
        ).count()
        completed = LessonProgress._base_manager.filter(
            course=enrollment.course,
            user=request.user,
            lesson__is_published=True,
            lesson__module__is_published=True,
        ).count()
        progress_rows.append({
            'enrollment': enrollment,
            'completed': completed,
            'total': total,
            'percent': round(completed * 100 / total) if total else 0,
        })
    return render(request, 'lms/my_courses.html', {
        'enrollments': enrollments,
        'progress_rows': progress_rows,
    })


@open_platform_only
@login_required
@require_POST
def enroll_in_open_course(request, pk):
    require_open_platform(request)
    if not user_has_open_learning_access(request.user):
        raise PermissionDenied('Your account does not have access to the open learning platform.')
    course = get_object_or_404(
        CourseOffering.objects.filter(
            owner_scope=CourseOffering.SCOPE_INDEPENDENT,
            tenant__isnull=True,
            is_published=True,
            independent_instructor__verification_status=IndependentInstructorProfile.STATUS_APPROVED,
        ),
        pk=pk,
    )
    existing = CourseEnrollment.objects.filter(course=course, user=request.user).first()
    if existing is None:
        status = (
            CourseEnrollment.STATUS_ACTIVE
            if course.enrollment_policy == CourseOffering.ENROLLMENT_OPEN
            else CourseEnrollment.STATUS_PENDING
        )
        CourseEnrollment.objects.create(
            course=course,
            user=request.user,
            tenant=None,
            status=status,
        )
        if status == CourseEnrollment.STATUS_ACTIVE:
            messages.success(request, 'You are enrolled in this course.')
        else:
            messages.success(request, 'Your enrolment request has been sent to the instructor.')
    elif existing.status == CourseEnrollment.STATUS_WITHDRAWN:
        existing.status = (
            CourseEnrollment.STATUS_ACTIVE
            if course.enrollment_policy == CourseOffering.ENROLLMENT_OPEN
            else CourseEnrollment.STATUS_PENDING
        )
        existing.reviewed_at = None
        existing.reviewed_by = None
        existing.save()
        messages.success(request, 'Your enrolment request has been renewed.')
    else:
        messages.info(request, 'You already have an enrolment or request for this course.')
    return redirect('lms:open_course_detail', pk=course.pk)


@open_platform_only
@login_required
def instructor_apply(request):
    require_open_platform(request)
    if not user_has_open_learning_access(request.user):
        raise PermissionDenied('Register for open learning before applying to teach.')
    OpenLearningAccount.objects.get_or_create(user=request.user)
    instructor = get_independent_instructor(request.user)
    if instructor and instructor.verification_status == IndependentInstructorProfile.STATUS_APPROVED:
        return redirect('lms:instructor_dashboard')

    form = InstructorApplicationForm(
        request.POST or None,
        instance=instructor,
    )
    if request.method == 'POST' and form.is_valid():
        instructor = form.save(commit=False)
        instructor.user = request.user
        instructor.verification_status = IndependentInstructorProfile.STATUS_PENDING
        instructor.reviewed_at = None
        instructor.reviewed_by = None
        instructor.review_notes = ''
        instructor.save()
        messages.success(request, 'Your instructor application has been submitted for review.')
        return redirect('lms:instructor_dashboard')
    return render(request, 'lms/instructor_application.html', {'form': form})


@open_platform_only
@login_required
def instructor_dashboard(request):
    require_open_platform(request)
    instructor = get_independent_instructor(request.user)
    if instructor is None:
        return redirect('lms:instructor_apply')
    courses = CourseOffering.objects.filter(
        owner_scope=CourseOffering.SCOPE_INDEPENDENT,
        tenant__isnull=True,
        independent_instructor=instructor,
    ).annotate(
        pending_enrollment_count=Count(
            'enrollments',
            filter=Q(enrollments__status=CourseEnrollment.STATUS_PENDING),
        ),
        active_enrollment_count=Count(
            'enrollments',
            filter=Q(enrollments__status=CourseEnrollment.STATUS_ACTIVE),
        ),
    ).order_by('-updated_at')
    return render(request, 'lms/instructor_dashboard.html', {
        'instructor': instructor,
        'courses': courses,
    })


@open_platform_only
@login_required
def independent_course_create(request):
    require_open_platform(request)
    instructor = get_independent_instructor(request.user)
    if instructor is None:
        return redirect('lms:instructor_apply')
    form = IndependentCourseForm(
        request.POST or None,
        instructor=instructor,
        instructor_approved=instructor.is_approved,
    )
    if request.method == 'POST' and form.is_valid():
        course = form.save(commit=False)
        course.owner_scope = CourseOffering.SCOPE_INDEPENDENT
        course.tenant = None
        course.term = None
        course.class_subject = None
        course.independent_instructor = instructor
        course.created_by = request.user
        if not instructor.is_approved:
            course.is_published = False
        course.save()
        messages.success(request, 'Course draft created.')
        return redirect('lms:instructor_dashboard')
    return render(request, 'lms/independent_course_form.html', {
        'form': form,
        'page_title': 'Create independent course',
    })


@open_platform_only
@login_required
def independent_course_edit(request, pk):
    require_open_platform(request)
    instructor = get_independent_instructor(request.user)
    if instructor is None:
        raise PermissionDenied('An instructor application is required to manage courses.')
    course = get_object_or_404(
        CourseOffering.objects.filter(
            tenant__isnull=True,
            owner_scope=CourseOffering.SCOPE_INDEPENDENT,
            independent_instructor=instructor,
        ),
        pk=pk,
    )
    form = IndependentCourseForm(
        request.POST or None,
        instance=course,
        instructor=instructor,
        instructor_approved=instructor.is_approved,
    )
    if request.method == 'POST' and form.is_valid():
        course = form.save(commit=False)
        if not instructor.is_approved:
            course.is_published = False
        course.save()
        messages.success(request, 'Course updated.')
        return redirect('lms:instructor_dashboard')
    return render(request, 'lms/independent_course_form.html', {
        'form': form,
        'page_title': 'Edit independent course',
        'course': course,
    })


@open_platform_only
@login_required
@require_http_methods(['GET', 'POST'])
def instructor_enrollments(request, pk):
    require_open_platform(request)
    instructor = get_independent_instructor(request.user)
    if instructor is None:
        raise PermissionDenied('An instructor application is required.')
    course = get_object_or_404(
        CourseOffering.objects.filter(
            tenant__isnull=True,
            owner_scope=CourseOffering.SCOPE_INDEPENDENT,
            independent_instructor=instructor,
        ),
        pk=pk,
    )

    if request.method == 'POST':
        enrollment = get_object_or_404(
            CourseEnrollment.objects.filter(
                course=course,
                tenant__isnull=True,
                status=CourseEnrollment.STATUS_PENDING,
            ),
            pk=request.POST.get('enrollment_id'),
        )
        action = request.POST.get('action')
        if action not in ('approve', 'reject'):
            raise PermissionDenied('Choose a valid enrolment decision.')
        enrollment.status = (
            CourseEnrollment.STATUS_ACTIVE
            if action == 'approve'
            else CourseEnrollment.STATUS_REJECTED
        )
        enrollment.reviewed_at = timezone.now()
        enrollment.reviewed_by = request.user
        enrollment.save()
        messages.success(request, 'Enrolment request updated.')
        return redirect('lms:instructor_enrollments', pk=course.pk)

    enrollments = course.enrollments.select_related('user').order_by('-enrolled_at')
    return render(request, 'lms/instructor_enrollments.html', {
        'course': course,
        'enrollments': enrollments,
    })


@open_platform_only
@login_required
def platform_instructors(request):
    require_open_platform(request)
    if not request.user.is_superuser:
        raise PermissionDenied('Only platform administrators can review independent instructors.')
    instructors = IndependentInstructorProfile.objects.select_related(
        'user',
        'reviewed_by',
    ).order_by('verification_status', 'applied_at')
    return render(request, 'lms/platform_instructors.html', {'instructors': instructors})


@open_platform_only
@login_required
@require_POST
def review_instructor(request, pk):
    require_open_platform(request)
    if not request.user.is_superuser:
        raise PermissionDenied('Only platform administrators can review independent instructors.')
    instructor = get_object_or_404(IndependentInstructorProfile, pk=pk)
    action = request.POST.get('action')
    if action not in ('approve', 'reject'):
        raise PermissionDenied('Choose a valid instructor review decision.')
    instructor.verification_status = (
        IndependentInstructorProfile.STATUS_APPROVED
        if action == 'approve'
        else IndependentInstructorProfile.STATUS_REJECTED
    )
    instructor.reviewed_at = timezone.now()
    instructor.reviewed_by = request.user
    instructor.review_notes = request.POST.get('review_notes', '').strip()
    instructor.save()
    if action == 'reject':
        CourseOffering.objects.filter(
            owner_scope=CourseOffering.SCOPE_INDEPENDENT,
            tenant__isnull=True,
            independent_instructor=instructor,
        ).update(is_published=False)
    messages.success(request, 'Instructor review has been recorded.')
    return redirect('lms:platform_instructors')


@login_required
def guardian_wards(request):
    tenant = require_lms_tenant(request)
    grants = GuardianWardAccess._base_manager.filter(
        tenant=tenant,
        user=request.user,
        is_active=True,
        student__status='active',
        student__guardian_email__iexact=request.user.email,
    ).select_related('student', 'student__student_class')
    requests = GuardianAccessRequest._base_manager.filter(
        tenant=tenant,
        user=request.user,
    ).select_related('student').order_by('-created_at')[:10]
    return render(request, 'lms/guardian_wards.html', {
        'grants': grants,
        'requests': requests,
    })


@login_required
@require_http_methods(['GET', 'POST'])
def guardian_access_request(request):
    tenant = require_lms_tenant(request)
    form = GuardianAccessRequestForm(
        request.POST or None,
        user=request.user,
        tenant=tenant,
    )
    if request.method == 'POST' and form.is_valid():
        student = form.student
        grant = GuardianWardAccess._base_manager.filter(
            tenant=tenant,
            student=student,
            user=request.user,
            is_active=True,
        ).first()
        if grant:
            messages.info(request, 'You already have access to this ward.')
            return redirect('lms:guardian_wards')

        access_request = GuardianAccessRequest._base_manager.filter(
            tenant=tenant,
            student=student,
            user=request.user,
        ).order_by('-created_at').first()
        now = timezone.now()
        if access_request and access_request.status == GuardianAccessRequest.STATUS_VERIFIED:
            messages.info(request, 'Your request is waiting for school administrator review.')
            return redirect('lms:guardian_wards')
        if (
            access_request
            and access_request.status == GuardianAccessRequest.STATUS_PENDING
            and access_request.expires_at > now
            and access_request.verification_attempts < 5
        ):
            return redirect('lms:guardian_verify', pk=access_request.pk)

        code = f'{secrets.randbelow(900000) + 100000:06d}'
        try:
            sent = send_mail(
                'Daarul Portal guardian access verification',
                f'Your verification code is {code}. It expires in 10 minutes.',
                None,
                [student.guardian_email],
                fail_silently=False,
            )
        except (SMTPException, OSError):
            logger.exception('Could not send a guardian access verification email.')
            messages.error(request, 'The verification email could not be sent. Please try again later.')
            return render(request, 'lms/guardian_access_request.html', {'form': form})
        if sent != 1:
            messages.error(request, 'The verification email could not be delivered. Please try again later.')
            return render(request, 'lms/guardian_access_request.html', {'form': form})

        access_request = access_request or GuardianAccessRequest(
            tenant=tenant,
            student=student,
            user=request.user,
        )
        access_request.guardian_email = student.guardian_email
        access_request.code_hash = make_password(code)
        access_request.expires_at = now + timedelta(minutes=10)
        access_request.verification_attempts = 0
        access_request.verified_at = None
        access_request.status = GuardianAccessRequest.STATUS_PENDING
        access_request.reviewed_by = None
        access_request.reviewed_at = None
        access_request.full_clean()
        access_request.save()
        messages.success(request, 'A verification code has been emailed to the guardian contact on file.')
        return redirect('lms:guardian_verify', pk=access_request.pk)
    return render(request, 'lms/guardian_access_request.html', {'form': form})


@login_required
@require_http_methods(['GET', 'POST'])
def guardian_verify(request, pk):
    tenant = require_lms_tenant(request)
    access_request = get_object_or_404(
        GuardianAccessRequest._base_manager.filter(
            tenant=tenant,
            user=request.user,
            status=GuardianAccessRequest.STATUS_PENDING,
        ),
        pk=pk,
    )
    form = GuardianVerifyForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        now = timezone.now()
        if access_request.expires_at <= now or access_request.verification_attempts >= 5:
            access_request.status = GuardianAccessRequest.STATUS_REJECTED
            access_request.save(update_fields=['status'])
            messages.error(request, 'This verification code has expired. Request a new code.')
            return redirect('lms:guardian_wards')
        access_request.verification_attempts += 1
        if check_password(form.cleaned_data['code'], access_request.code_hash):
            access_request.status = GuardianAccessRequest.STATUS_VERIFIED
            access_request.verified_at = now
            access_request.code_hash = ''
            access_request.save(update_fields=[
                'status',
                'verified_at',
                'code_hash',
                'verification_attempts',
            ])
            messages.success(request, 'Email verified. Your school must now approve ward access.')
            return redirect('lms:guardian_wards')
        if access_request.verification_attempts >= 5:
            access_request.status = GuardianAccessRequest.STATUS_REJECTED
        access_request.save(update_fields=['status', 'verification_attempts'])
        form.add_error('code', 'That code is not valid.')
    return render(request, 'lms/guardian_verify.html', {
        'form': form,
        'access_request': access_request,
    })


@login_required
def guardian_review_queue(request):
    tenant = require_lms_tenant(request)
    if not user_is_lms_admin(request.user, tenant):
        raise PermissionDenied('Only this school’s administrator can review guardian access.')
    requests = GuardianAccessRequest._base_manager.filter(
        tenant=tenant,
        status=GuardianAccessRequest.STATUS_VERIFIED,
    ).select_related('student', 'user').order_by('created_at')
    grants = GuardianWardAccess._base_manager.filter(
        tenant=tenant,
        is_active=True,
    ).select_related('student', 'user', 'approved_by').order_by('student__surname')
    return render(request, 'lms/guardian_review_queue.html', {
        'requests': requests,
        'grants': grants,
    })


@login_required
@require_POST
def review_guardian_access(request, pk):
    tenant = require_lms_tenant(request)
    if not user_is_lms_admin(request.user, tenant):
        raise PermissionDenied('Only this school’s administrator can review guardian access.')
    access_request = get_object_or_404(
        GuardianAccessRequest._base_manager.filter(
            tenant=tenant,
            status=GuardianAccessRequest.STATUS_VERIFIED,
        ),
        pk=pk,
    )
    action = request.POST.get('action')
    if action not in ('approve', 'reject'):
        raise PermissionDenied('Choose a valid guardian access decision.')
    access_request.reviewed_by = request.user
    access_request.reviewed_at = timezone.now()
    if action == 'approve':
        if (
            access_request.student.status != 'active'
            or access_request.student.guardian_email.casefold() != access_request.user.email.casefold()
        ):
            raise PermissionDenied('Guardian details no longer match the active student record.')
        grant, _ = GuardianWardAccess._base_manager.get_or_create(
            tenant=tenant,
            student=access_request.student,
            user=access_request.user,
            defaults={
                'verified_at': access_request.verified_at,
                'approved_by': request.user,
                'is_active': True,
            },
        )
        grant.verified_at = access_request.verified_at
        grant.approved_by = request.user
        grant.is_active = True
        grant.full_clean()
        grant.save()
        access_request.status = GuardianAccessRequest.STATUS_APPROVED
        messages.success(request, 'Guardian ward access approved.')
    else:
        access_request.status = GuardianAccessRequest.STATUS_REJECTED
        messages.success(request, 'Guardian access request rejected.')
    access_request.save(update_fields=['status', 'reviewed_by', 'reviewed_at'])
    return redirect('lms:guardian_review_queue')


@login_required
@require_POST
def revoke_guardian_access(request, pk):
    tenant = require_lms_tenant(request)
    if not user_is_lms_admin(request.user, tenant):
        raise PermissionDenied('Only this school’s administrator can revoke guardian access.')
    grant = get_object_or_404(
        GuardianWardAccess._base_manager.filter(tenant=tenant, is_active=True),
        pk=pk,
    )
    grant.is_active = False
    grant.save(update_fields=['is_active'])
    messages.success(request, 'Guardian access revoked.')
    return redirect('lms:guardian_review_queue')


@login_required
@require_POST
def select_guardian_ward(request, student_pk):
    tenant = require_lms_tenant(request)
    grant = get_object_or_404(
        GuardianWardAccess._base_manager.filter(
            tenant=tenant,
            user=request.user,
            student_id=student_pk,
            is_active=True,
            student__status='active',
            student__guardian_email__iexact=request.user.email,
        ),
    )
    from students.portal_access import GUARDIAN_PORTAL_STUDENT_SESSION_KEY

    request.session[GUARDIAN_PORTAL_STUDENT_SESSION_KEY] = grant.student_id
    messages.success(request, f'Viewing the student portal for {grant.student.full_name()}.')
    return redirect('students:student_portal_dashboard')


@login_required
@require_POST
def leave_guardian_ward(request):
    from students.portal_access import GUARDIAN_PORTAL_STUDENT_SESSION_KEY

    request.session.pop(GUARDIAN_PORTAL_STUDENT_SESSION_KEY, None)
    messages.info(request, 'You have left ward portal access.')
    return redirect('lms:guardian_wards')
