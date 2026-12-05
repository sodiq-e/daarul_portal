from functools import wraps
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import HttpResponseRedirect

from school_classes.models import ClassTeacher, Teacher
from settingsapp.models import TenantMembership
from settingsapp.tenant_utils import get_request_tenant
from students.models import Student
from .models import (
    CourseEnrollment,
    CourseOffering,
    IndependentInstructorProfile,
    OpenLearningAccount,
)


def require_lms_tenant(request):
    tenant = get_request_tenant(request)
    if tenant is None:
        raise PermissionDenied('Learning Management is available through a school portal.')
    return tenant


def require_open_platform(request):
    if get_request_tenant(request) is None:
        return None
    if request.method not in ('GET', 'HEAD'):
        raise PermissionDenied('Open-learning actions must be completed on the platform host.')

    root_host = settings.PLATFORM_ROOT_HOST
    parsed_root = urlsplit(f'//{root_host}')
    if not parsed_root.hostname:
        raise PermissionDenied('The platform root host is not configured.')
    current_port = request.get_port()
    default_port = '443' if request.scheme == 'https' else '80'
    if parsed_root.port is None and current_port != default_port:
        root_host = f'{root_host}:{current_port}'
    return HttpResponseRedirect(
        f'{request.scheme}://{root_host}{request.get_full_path()}',
    )


def open_platform_only(view_func):
    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        response = require_open_platform(request)
        if response is not None:
            return response
        return view_func(request, *args, **kwargs)

    return wrapped


def user_has_open_learning_access(user):
    if not user.is_authenticated or not user.is_active:
        return False
    try:
        if user.profile.is_approved:
            return True
    except AttributeError:
        pass
    return OpenLearningAccount.objects.filter(user=user, is_active=True).exists()


def user_is_lms_admin(user, tenant):
    return TenantMembership.objects.filter(
        user=user,
        tenant=tenant,
        role='school_admin',
        is_active=True,
    ).exists()


def get_lms_teacher(user, tenant):
    profile = getattr(user, 'profile', None)
    if not profile or not profile.is_approved:
        return None
    return Teacher.objects.filter(
        user=user,
        tenant=tenant,
        is_active=True,
        is_approved=True,
    ).first()


def get_lms_student(user, tenant):
    return Student.objects.filter(
        user=user,
        tenant=tenant,
        status='active',
    ).select_related('student_class').first()


def get_independent_instructor(user):
    return IndependentInstructorProfile.objects.filter(user=user).first()


def course_access_role(request, course, tenant):
    user = request.user
    if not user.is_authenticated or not user.is_active:
        return None

    if course.owner_scope == CourseOffering.SCOPE_SCHOOL:
        if tenant is None or course.tenant_id != tenant.pk:
            return None
        if user_is_lms_admin(user, tenant):
            return 'administrator'
        teacher = get_lms_teacher(user, tenant)
        if teacher and ClassTeacher.objects.filter(
            tenant=tenant,
            teacher=teacher,
            school_class_id=course.class_subject.school_class_id,
            subject_id=course.class_subject.subject_id,
            is_active=True,
        ).exists():
            return 'teacher'
        student = get_lms_student(user, tenant)
        from students.portal_access import get_portal_student, is_guardian_portal_request

        portal_student = get_portal_student(request)
        guardian_view = bool(portal_student and is_guardian_portal_request(request, portal_student))
        if guardian_view:
            student = portal_student
        if (
            student
            and student.student_class_id == course.class_subject.school_class_id
            and CourseEnrollment._base_manager.filter(
                course=course,
                tenant=tenant,
                user_id=student.user_id,
                student=student,
                status=CourseEnrollment.STATUS_ACTIVE,
            ).exists()
        ):
            return 'guardian' if guardian_view else 'student'
        return None

    if tenant is not None or course.tenant_id is not None:
        return None
    instructor = get_independent_instructor(user)
    if instructor and course.independent_instructor_id == instructor.pk:
        return 'instructor'
    if (
        user_has_open_learning_access(user)
        and CourseEnrollment._base_manager.filter(
            course=course,
            tenant__isnull=True,
            user=user,
            status=CourseEnrollment.STATUS_ACTIVE,
        ).exists()
    ):
        return 'learner'
    return None


def teacher_class_subject_filter(teacher, tenant, prefix=''):
    assignments = ClassTeacher.objects.filter(
        tenant=tenant,
        teacher=teacher,
        is_active=True,
    ).values_list('school_class_id', 'subject_id')
    assignment_filter = Q(pk__in=[])
    for school_class_id, subject_id in assignments:
        assignment_filter |= Q(
            **{
                f'{prefix}school_class_id': school_class_id,
                f'{prefix}subject_id': subject_id,
            }
        )
    return assignment_filter


def offerings_for_teacher(queryset, teacher, tenant):
    assignment_filter = teacher_class_subject_filter(
        teacher,
        tenant,
        prefix='class_subject__',
    )
    return queryset.filter(assignment_filter)
