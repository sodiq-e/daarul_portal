import base64
from importlib import import_module
import json
import re
from types import SimpleNamespace
from datetime import timedelta

from django.apps import apps
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Profile
from cbt.models import CBTExam
from exams.models import ClassSubject, Subject, Term
from school_classes.models import ClassTeacher, SchoolClasses, Teacher
from settingsapp.models import Tenant, TenantMembership
from students.models import Student

from .models import (
    CourseEnrollment,
    AssignmentSubmission,
    CourseAssignment,
    CourseCBTLink,
    CourseDiscussionMembership,
    CourseDiscussionMessage,
    CourseDiscussionThread,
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
    LessonProgress,
    LearningResource,
    LiveClassAttendance,
    OpenLearningAccount,
)
from .forms import LearningResourceForm


@override_settings(
    ALLOWED_HOSTS=['testserver', 'localhost', 'lms-a.localhost', 'lms-b.localhost'],
    PLATFORM_ROOT_HOST='localhost',
)
class CourseOfferingAccessTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(
            name='LMS School A',
            slug='lms-a',
            hostname='lms-a.localhost',
        )
        self.school_class = SchoolClasses.objects.create(
            tenant=self.tenant,
            class_name='JSS 1',
        )
        self.subject = Subject.objects.create(
            tenant=self.tenant,
            name='Mathematics',
            code='MTH',
        )
        self.class_subject = ClassSubject.objects.create(
            tenant=self.tenant,
            school_class=self.school_class,
            subject=self.subject,
        )
        self.term = Term.objects.create(
            tenant=self.tenant,
            name='first',
            display_name='First Term',
            academic_year='2026/2027',
        )
        self.course = CourseOffering.objects.create(
            tenant=self.tenant,
            class_subject=self.class_subject,
            term=self.term,
            is_published=True,
        )

        user_model = get_user_model()
        self.admin = user_model.objects.create_user(username='lms-admin', password='pass')
        TenantMembership.objects.create(
            user=self.admin,
            tenant=self.tenant,
            role='school_admin',
        )

        self.teacher_user = user_model.objects.create_user(username='lms-teacher', password='pass')
        teacher_profile, _ = Profile.objects.get_or_create(user=self.teacher_user)
        teacher_profile.is_approved = True
        teacher_profile.save()
        self.teacher = Teacher.objects.create(
            user=self.teacher_user,
            tenant=self.tenant,
            employee_id='LMS-T-1',
            is_approved=True,
        )
        ClassTeacher.objects.create(
            tenant=self.tenant,
            teacher=self.teacher,
            school_class=self.school_class,
            subject=self.subject,
            is_active=True,
        )

        self.student_user = user_model.objects.create_user(username='lms-student', password='pass')
        self.student = Student.objects.create(
            tenant=self.tenant,
            user=self.student_user,
            admission_no='LMS-S-1',
            surname='Student',
            student_class=self.school_class,
        )
        self.assertTrue(
            CourseEnrollment.objects.filter(
                course=self.course,
                user=self.student_user,
                status=CourseEnrollment.STATUS_ACTIVE,
            ).exists()
        )

    def test_admin_can_create_course_offering_through_portal(self):
        second_term = Term.objects.create(
            tenant=self.tenant,
            name='second',
            display_name='Second Term',
            academic_year='2026/2027',
        )
        self.client.force_login(self.admin)
        response = self.client.post(
            '/lms/manage/create/',
            {
                'class_subject': self.class_subject.pk,
                'term': second_term.pk,
                'title': 'Mathematics First Term',
                'description': 'Core mathematics topics.',
                'is_published': 'on',
            },
            HTTP_HOST=self.tenant.hostname,
        )

        self.assertRedirects(
            response,
            '/lms/manage/',
            fetch_redirect_response=False,
        )
        course = CourseOffering.objects.get(title='Mathematics First Term')
        self.assertEqual(course.tenant, self.tenant)
        self.assertEqual(course.term, second_term)
        self.assertTrue(course.is_published)

    def test_teacher_can_create_course_only_for_an_active_teaching_assignment(self):
        second_term = Term.objects.create(
            tenant=self.tenant,
            name='second',
            display_name='Second Term',
            academic_year='2026/2027',
        )
        other_class = SchoolClasses.objects.create(
            tenant=self.tenant,
            class_name='JSS 2',
        )
        other_class_subject = ClassSubject.objects.create(
            tenant=self.tenant,
            school_class=other_class,
            subject=self.subject,
        )
        self.client.force_login(self.teacher_user)

        form_response = self.client.get(
            '/lms/manage/create/',
            HTTP_HOST=self.tenant.hostname,
        )
        allowed_class_subjects = form_response.context['form'].fields[
            'class_subject'
        ].queryset
        self.assertIn(self.class_subject, allowed_class_subjects)
        self.assertNotIn(other_class_subject, allowed_class_subjects)

        response = self.client.post(
            '/lms/manage/create/',
            {
                'class_subject': self.class_subject.pk,
                'term': second_term.pk,
                'title': 'Teacher-created Mathematics',
                'description': 'Course activities for this class.',
                'is_published': 'on',
            },
            HTTP_HOST=self.tenant.hostname,
        )

        self.assertRedirects(
            response,
            '/lms/',
            fetch_redirect_response=False,
        )
        course = CourseOffering.objects.get(title='Teacher-created Mathematics')
        self.assertEqual(course.tenant, self.tenant)
        self.assertEqual(course.class_subject, self.class_subject)
        self.assertEqual(course.created_by, self.teacher_user)
        self.assertTrue(course.is_published)
        self.assertTrue(
            CourseEnrollment.objects.filter(
                course=course,
                user=self.student_user,
                status=CourseEnrollment.STATUS_ACTIVE,
            ).exists()
        )

    def test_teacher_only_sees_courses_for_active_class_subject_assignments(self):
        self.client.force_login(self.teacher_user)
        response = self.client.get('/lms/', HTTP_HOST=self.tenant.hostname)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Mathematics')
        self.assertContains(response, 'Create course for my assignment')
        detail_response = self.client.get(
            f'/lms/courses/{self.course.pk}/',
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertContains(detail_response, 'Set up this course')
        self.assertContains(detail_response, 'Add module')
        self.assertContains(detail_response, 'Add assignment')
        self.assertContains(detail_response, 'Link CBT quiz or exam')

        unassigned_user = get_user_model().objects.create_user(
            username='lms-unassigned-teacher',
            password='pass',
        )
        profile, _ = Profile.objects.get_or_create(user=unassigned_user)
        profile.is_approved = True
        profile.save()
        Teacher.objects.create(
            user=unassigned_user,
            tenant=self.tenant,
            employee_id='LMS-T-2',
            is_approved=True,
        )
        self.client.force_login(unassigned_user)
        create_response = self.client.get(
            '/lms/manage/create/',
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(create_response.status_code, 403)
        response = self.client.get(
            f'/lms/courses/{self.course.pk}/',
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(response.status_code, 404)

    def test_teacher_empty_course_list_explains_how_to_get_started(self):
        self.course.delete()
        self.client.force_login(self.teacher_user)

        response = self.client.get('/lms/', HTTP_HOST=self.tenant.hostname)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'No courses are linked to your teaching assignments yet')
        self.assertContains(response, 'Create a course for one of your active class and subject assignments')
        self.assertContains(response, 'Add module')
        self.assertContains(response, 'href="/lms/manage/create/"')

    def test_student_only_sees_published_courses_for_current_class(self):
        other_class = SchoolClasses.objects.create(
            tenant=self.tenant,
            class_name='JSS 2',
        )
        other_class_subject = ClassSubject.objects.create(
            tenant=self.tenant,
            school_class=other_class,
            subject=self.subject,
        )
        CourseOffering.objects.create(
            tenant=self.tenant,
            class_subject=other_class_subject,
            term=self.term,
            title='Other class course',
            is_published=True,
        )
        CourseOffering.objects.create(
            tenant=self.tenant,
            class_subject=self.class_subject,
            term=Term.objects.create(
                tenant=self.tenant,
                name='second',
                display_name='Second Term',
                academic_year='2026/2027',
            ),
            title='Unpublished course',
            is_published=False,
        )

        self.client.force_login(self.student_user)
        response = self.client.get('/lms/', HTTP_HOST=self.tenant.hostname)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Mathematics')
        self.assertNotContains(response, 'Other class course')
        self.assertNotContains(response, 'Unpublished course')

    def test_school_admin_cannot_manage_another_tenant(self):
        other_tenant = Tenant.objects.create(
            name='LMS School B',
            slug='lms-b',
            hostname='lms-b.localhost',
        )
        self.client.force_login(self.admin)

        response = self.client.get('/lms/manage/', HTTP_HOST=other_tenant.hostname)

        self.assertEqual(response.status_code, 403)

    def test_platform_superuser_cannot_manage_school_lms_without_membership(self):
        platform_admin = get_user_model().objects.create_superuser(
            username='platform-admin',
            email='platform-admin@example.com',
            password='pass',
        )
        self.client.force_login(platform_admin)

        response = self.client.get('/lms/manage/', HTTP_HOST=self.tenant.hostname)

        self.assertEqual(response.status_code, 403)

    def test_lms_denies_requests_without_a_resolved_tenant(self):
        self.client.force_login(self.admin)

        response = self.client.get('/lms/manage/', HTTP_HOST='testserver')

        self.assertEqual(response.status_code, 403)

    def test_course_cannot_link_a_class_subject_from_another_tenant(self):
        other_tenant = Tenant.objects.create(
            name='LMS School B',
            slug='lms-b',
            hostname='lms-b.localhost',
        )
        other_class = SchoolClasses.objects.create(
            tenant=other_tenant,
            class_name='JSS 1',
        )
        other_subject = Subject.objects.create(
            tenant=other_tenant,
            name='Science',
            code='SCI',
        )
        other_class_subject = ClassSubject.objects.create(
            tenant=other_tenant,
            school_class=other_class,
            subject=other_subject,
        )
        course = CourseOffering(
            tenant=self.tenant,
            class_subject=other_class_subject,
            term=self.term,
        )

        with self.assertRaises(ValidationError):
            course.full_clean()

    def test_independent_signup_uses_same_auth_user_without_school_records(self):
        response = self.client.post(
            '/lms/register/',
            {
                'username': 'open-learner',
                'email': 'open-learner@example.com',
                'first_name': 'Open',
                'last_name': 'Learner',
                'password1': 'OpenLearnerPass123!',
                'password2': 'OpenLearnerPass123!',
            },
            HTTP_HOST='testserver',
        )

        self.assertRedirects(response, '/login/', fetch_redirect_response=False)
        user = get_user_model().objects.get(username='open-learner')
        self.assertTrue(user.is_active)
        self.assertFalse(user.profile.is_approved)
        self.assertTrue(OpenLearningAccount.objects.filter(user=user, is_active=True).exists())
        self.assertFalse(Student.objects.filter(user=user).exists())
        self.assertFalse(TenantMembership.objects.filter(user=user).exists())

        login_response = self.client.post(
            '/login/',
            {'username': 'open-learner', 'password': 'OpenLearnerPass123!'},
            HTTP_HOST='testserver',
        )
        self.assertEqual(login_response.status_code, 302)
        self.assertEqual(int(self.client.session['_auth_user_id']), user.pk)

    def test_independent_account_approval_does_not_approve_school_membership(self):
        user = get_user_model().objects.create_user(
            username='open-and-school',
            password='OpenAndSchoolPass123!',
            is_active=True,
        )
        Profile.objects.get_or_create(user=user)
        OpenLearningAccount.objects.create(user=user)
        TenantMembership.objects.create(
            user=user,
            tenant=self.tenant,
            role='student',
            is_active=True,
        )

        root_login = self.client.post(
            '/login/',
            {'username': 'open-and-school', 'password': 'OpenAndSchoolPass123!'},
            HTTP_HOST='testserver',
        )
        self.client.logout()
        school_login = self.client.post(
            '/login/',
            {'username': 'open-and-school', 'password': 'OpenAndSchoolPass123!'},
            HTTP_HOST=self.tenant.hostname,
        )

        self.assertEqual(root_login.status_code, 302)
        self.assertEqual(school_login.status_code, 200)
        self.assertFalse(user.profile.is_approved)

    def test_existing_school_student_can_enrol_in_open_course_with_same_account(self):
        student_profile, _ = Profile.objects.get_or_create(user=self.student_user)
        student_profile.is_approved = True
        student_profile.save()

        instructor_user = get_user_model().objects.create_user(
            username='open-course-owner',
            password='OpenCourseOwnerPass123!',
        )
        Profile.objects.get_or_create(user=instructor_user)
        OpenLearningAccount.objects.create(user=instructor_user)
        instructor = IndependentInstructorProfile.objects.create(
            user=instructor_user,
            verification_status=IndependentInstructorProfile.STATUS_APPROVED,
        )
        open_course = CourseOffering.objects.create(
            owner_scope=CourseOffering.SCOPE_INDEPENDENT,
            independent_instructor=instructor,
            title='Independent Mathematics',
            category='Mathematics',
            is_published=True,
        )

        login_response = self.client.post(
            '/login/',
            {'username': 'lms-student', 'password': 'pass'},
            HTTP_HOST='testserver',
        )
        enroll_response = self.client.post(
            f'/lms/open/{open_course.pk}/enroll/',
            HTTP_HOST='testserver',
        )

        self.assertEqual(login_response.status_code, 302)
        self.assertEqual(enroll_response.status_code, 302)
        self.assertEqual(
            CourseEnrollment.objects.get(course=open_course, user=self.student_user).status,
            CourseEnrollment.STATUS_ACTIVE,
        )
        self.assertIsNone(
            CourseEnrollment.objects.get(course=open_course, user=self.student_user).tenant_id,
        )
        self.assertEqual(get_user_model().objects.filter(username='lms-student').count(), 1)
        self.assertTrue(Student.objects.filter(pk=self.student.pk, user=self.student_user).exists())
        self.assertFalse(OpenLearningAccount.objects.filter(user=self.student_user).exists())

    def test_existing_school_teacher_can_apply_as_independent_instructor(self):
        user_count = get_user_model().objects.count()

        login_response = self.client.post(
            '/login/',
            {'username': 'lms-teacher', 'password': 'pass'},
            HTTP_HOST='testserver',
        )
        apply_response = self.client.post(
            '/lms/instructor/apply/',
            {
                'bio': 'I teach mathematics independently.',
                'qualifications': 'BSc Mathematics',
            },
            HTTP_HOST='testserver',
        )

        self.assertEqual(login_response.status_code, 302)
        self.assertEqual(apply_response.status_code, 302)
        self.assertTrue(Teacher.objects.filter(pk=self.teacher.pk, user=self.teacher_user).exists())
        self.assertTrue(
            IndependentInstructorProfile.objects.filter(
                user=self.teacher_user,
                verification_status=IndependentInstructorProfile.STATUS_PENDING,
            ).exists()
        )
        self.assertTrue(OpenLearningAccount.objects.filter(user=self.teacher_user).exists())
        self.assertEqual(get_user_model().objects.count(), user_count)

    def test_instructor_application_is_per_user_and_requires_platform_review(self):
        user = get_user_model().objects.create_user(
            username='open-instructor',
            password='OpenInstructorPass123!',
        )
        Profile.objects.get_or_create(user=user)
        OpenLearningAccount.objects.create(user=user)
        self.client.force_login(user)

        response = self.client.post(
            '/lms/instructor/apply/',
            {
                'bio': 'Independent mathematics instructor.',
                'qualifications': 'BSc Mathematics',
            },
            HTTP_HOST='testserver',
        )

        self.assertRedirects(
            response,
            '/lms/instructor/',
            fetch_redirect_response=False,
        )
        instructor = IndependentInstructorProfile.objects.get(user=user)
        self.assertEqual(
            instructor.verification_status,
            IndependentInstructorProfile.STATUS_PENDING,
        )
        self.assertFalse(user.profile.is_approved)

    def test_unapproved_instructor_can_only_create_unpublished_independent_drafts(self):
        user = get_user_model().objects.create_user(
            username='draft-instructor',
            password='DraftInstructorPass123!',
        )
        Profile.objects.get_or_create(user=user)
        OpenLearningAccount.objects.create(user=user)
        instructor = IndependentInstructorProfile.objects.create(
            user=user,
            verification_status=IndependentInstructorProfile.STATUS_PENDING,
        )
        self.client.force_login(user)

        response = self.client.post(
            '/lms/instructor/courses/create/',
            {
                'title': 'Independent Algebra',
                'category': 'Mathematics',
                'description': 'An introduction to algebra.',
                'enrollment_policy': CourseOffering.ENROLLMENT_OPEN,
                'is_published': 'on',
            },
            HTTP_HOST='testserver',
        )

        self.assertRedirects(
            response,
            '/lms/instructor/',
            fetch_redirect_response=False,
        )
        course = CourseOffering.objects.get(title='Independent Algebra')
        self.assertEqual(course.owner_scope, CourseOffering.SCOPE_INDEPENDENT)
        self.assertIsNone(course.tenant_id)
        self.assertEqual(course.independent_instructor, instructor)
        self.assertFalse(course.is_published)
        dashboard_response = self.client.get('/lms/instructor/', HTTP_HOST='testserver')
        self.assertContains(dashboard_response, 'Independent Algebra')
        draft_response = self.client.get(f'/lms/open/{course.pk}/', HTTP_HOST='testserver')
        self.assertContains(draft_response, 'You are managing this course as its instructor.')

    def test_course_discussion_uses_shared_messages_and_per_user_read_state(self):
        discussion_url = reverse(
            'lms:course_discussion',
            kwargs={'course_pk': self.course.pk},
        )
        self.client.force_login(self.teacher_user)
        first_view = self.client.get(discussion_url, HTTP_HOST=self.tenant.hostname)
        self.assertEqual(first_view.status_code, 200)
        self.assertContains(first_view, 'id="voice-record-btn"')
        self.assertContains(first_view, 'id="camera-btn"')
        self.assertContains(first_view, 'aria-label="Send message"')
        self.assertContains(first_view, 'discussion/messages/fetch/')
        thread = CourseDiscussionThread._base_manager.get(course=self.course)
        teacher_membership = CourseDiscussionMembership._base_manager.get(
            thread=thread,
            user=self.teacher_user,
        )
        self.assertIsNotNone(teacher_membership.last_read_at)

        teacher_send = self.client.post(
            discussion_url,
            {'content': 'Welcome to the course conversation.'},
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertRedirects(teacher_send, discussion_url, fetch_redirect_response=False)

        self.client.force_login(self.student_user)
        student_view = self.client.get(discussion_url, HTTP_HOST=self.tenant.hostname)
        self.assertContains(student_view, 'Welcome to the course conversation.')
        student_send = self.client.post(
            discussion_url,
            {'content': 'Thank you, teacher.'},
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertRedirects(student_send, discussion_url, fetch_redirect_response=False)
        self.assertEqual(
            CourseDiscussionMessage._base_manager.filter(thread=thread).count(),
            2,
        )

        self.client.force_login(self.teacher_user)
        course_url = reverse('lms:course_detail', kwargs={'pk': self.course.pk})
        unread_response = self.client.get(course_url, HTTP_HOST=self.tenant.hostname)
        self.assertContains(unread_response, '1 new')
        self.client.get(discussion_url, HTTP_HOST=self.tenant.hostname)
        read_response = self.client.get(course_url, HTTP_HOST=self.tenant.hostname)
        self.assertNotContains(read_response, '1 new')

    def test_course_discussion_live_endpoints_send_fetch_edit_and_delete_with_course_access(self):
        discussion_kwargs = {'course_pk': self.course.pk}
        send_url = reverse('lms:discussion_message_send', kwargs=discussion_kwargs)
        fetch_url = reverse('lms:discussion_messages_fetch', kwargs=discussion_kwargs)
        self.client.force_login(self.teacher_user)
        sent = self.client.post(
            send_url,
            {'content': 'Live course message'},
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(sent.status_code, 200)
        sent_message = sent.json()['message']
        self.assertEqual(sent_message['content'], 'Live course message')
        message_edit_url = reverse(
            'lms:discussion_message_edit',
            kwargs={**discussion_kwargs, 'message_pk': sent_message['id']},
        )

        self.client.force_login(self.student_user)
        received = self.client.get(
            fetch_url,
            {
                'since_id': 0,
                'updated_since': (timezone.now() - timedelta(seconds=2)).isoformat(),
            },
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(received.status_code, 200)
        self.assertEqual(received.json()['messages'][0]['id'], sent_message['id'])
        self.assertEqual(
            self.client.post(
                message_edit_url,
                {'content': 'Unauthorized edit'},
                HTTP_HOST=self.tenant.hostname,
            ).status_code,
            403,
        )

        self.client.force_login(self.teacher_user)
        edited = self.client.post(
            message_edit_url,
            {'content': 'Edited live course message'},
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(edited.status_code, 200)

        self.client.force_login(self.student_user)
        updates = self.client.get(
            fetch_url,
            {
                'since_id': sent_message['id'],
                'updated_since': (timezone.now() - timedelta(seconds=2)).isoformat(),
            },
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(updates.status_code, 200)
        self.assertEqual(updates.json()['messages'][0]['content'], 'Edited live course message')

        self.client.force_login(self.teacher_user)
        message_delete_url = reverse(
            'lms:discussion_message_delete',
            kwargs={**discussion_kwargs, 'message_pk': sent_message['id']},
        )
        deleted = self.client.post(message_delete_url, HTTP_HOST=self.tenant.hostname)
        self.assertEqual(deleted.status_code, 200)
        self.assertTrue(deleted.json()['message']['is_deleted'])

        outsider = get_user_model().objects.create_user(
            username='discussion-outsider',
            password='pass',
        )
        self.client.force_login(outsider)
        denied = self.client.get(fetch_url, HTTP_HOST=self.tenant.hostname)
        self.assertEqual(denied.status_code, 403)

    def test_independent_course_discussion_is_course_scoped(self):
        instructor_user = get_user_model().objects.create_user(
            username='open-course-instructor',
            password='pass',
        )
        instructor = IndependentInstructorProfile.objects.create(
            user=instructor_user,
            verification_status=IndependentInstructorProfile.STATUS_APPROVED,
        )
        course = CourseOffering.objects.create(
            owner_scope=CourseOffering.SCOPE_INDEPENDENT,
            independent_instructor=instructor,
            title='Open algebra',
            is_published=True,
        )
        learner = get_user_model().objects.create_user(
            username='open-course-learner',
            password='pass',
        )
        OpenLearningAccount.objects.create(user=learner)
        CourseEnrollment.objects.create(
            course=course,
            user=learner,
            status=CourseEnrollment.STATUS_ACTIVE,
        )
        discussion_url = reverse(
            'lms:course_discussion',
            kwargs={'course_pk': course.pk},
        )

        self.client.force_login(learner)
        response = self.client.post(
            discussion_url,
            {'content': 'Hello from an independent learner.'},
            HTTP_HOST='testserver',
        )
        self.assertRedirects(response, discussion_url, fetch_redirect_response=False)
        message = CourseDiscussionMessage._base_manager.get(thread__course=course)
        self.assertIsNone(message.tenant_id)
        self.assertEqual(message.content, 'Hello from an independent learner.')

        outsider = get_user_model().objects.create_user(
            username='open-course-outsider',
            password='pass',
        )
        OpenLearningAccount.objects.create(user=outsider)
        self.client.force_login(outsider)
        denied = self.client.get(discussion_url, HTTP_HOST='testserver')
        self.assertEqual(denied.status_code, 403)

    @override_settings(LMS_COURSE_STORAGE_CONFIGURED=False)
    def test_discussion_attachment_requires_private_storage(self):
        discussion_url = reverse(
            'lms:course_discussion',
            kwargs={'course_pk': self.course.pk},
        )
        self.client.force_login(self.student_user)
        response = self.client.post(
            discussion_url,
            {
                'content': '',
                'attachment': SimpleUploadedFile('lesson-notes.pdf', b'%PDF'),
            },
            HTTP_HOST=self.tenant.hostname,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Course file storage is not configured')
        self.assertFalse(CourseDiscussionMessage._base_manager.exists())

    def test_existing_discussion_posts_migrate_into_the_course_conversation(self):
        post = CoursePost.objects.create(
            course=self.course,
            tenant=self.tenant,
            author=self.teacher_user,
            post_type=CoursePost.TYPE_DISCUSSION,
            title='How do we solve this?',
            body='Share your reasoning.',
            is_published=True,
            is_pinned=True,
        )
        CoursePostReply.objects.create(
            course=self.course,
            tenant=self.tenant,
            post=post,
            author=self.student_user,
            body='I would start by isolating the variable.',
        )
        migration = import_module(
            'lms.migrations.0006_coursediscussionthread_coursediscussionmessage_and_more',
        )
        migration.migrate_existing_discussions(
            apps,
            SimpleNamespace(connection=connection),
        )

        thread = CourseDiscussionThread._base_manager.get(course=self.course)
        migrated_messages = list(
            CourseDiscussionMessage._base_manager.filter(thread=thread).order_by('created_at', 'pk'),
        )
        self.assertEqual(len(migrated_messages), 2)
        self.assertEqual(
            migrated_messages[0].content,
            'How do we solve this?\n\nShare your reasoning.',
        )
        self.assertTrue(migrated_messages[0].is_pinned)
        self.assertEqual(
            migrated_messages[1].content,
            'I would start by isolating the variable.',
        )

    def test_approved_instructor_can_publish_and_accept_open_enrolment(self):
        instructor_user = get_user_model().objects.create_user(
            username='approved-instructor',
            password='ApprovedInstructorPass123!',
        )
        Profile.objects.get_or_create(user=instructor_user)
        OpenLearningAccount.objects.create(user=instructor_user)
        instructor = IndependentInstructorProfile.objects.create(
            user=instructor_user,
            verification_status=IndependentInstructorProfile.STATUS_APPROVED,
        )
        self.client.force_login(instructor_user)

        create_response = self.client.post(
            '/lms/instructor/courses/create/',
            {
                'title': 'Public Algebra',
                'category': 'Mathematics',
                'description': 'An open algebra course.',
                'enrollment_policy': CourseOffering.ENROLLMENT_OPEN,
                'is_published': 'on',
            },
            HTTP_HOST='testserver',
        )
        self.assertRedirects(
            create_response,
            '/lms/instructor/',
            fetch_redirect_response=False,
        )
        course = CourseOffering.objects.get(title='Public Algebra')
        self.assertTrue(course.is_published)
        marketplace_response = self.client.get('/lms/marketplace/', HTTP_HOST='testserver')
        self.assertContains(marketplace_response, 'Public Algebra')
        self.assertNotContains(marketplace_response, 'Mathematics - JSS 1')

        learner = get_user_model().objects.create_user(
            username='marketplace-learner',
            password='MarketplaceLearnerPass123!',
        )
        Profile.objects.get_or_create(user=learner)
        OpenLearningAccount.objects.create(user=learner)
        self.client.force_login(learner)
        response = self.client.post(
            f'/lms/open/{course.pk}/enroll/',
            HTTP_HOST='testserver',
        )

        self.assertRedirects(
            response,
            f'/lms/open/{course.pk}/',
            fetch_redirect_response=False,
        )
        enrollment = CourseEnrollment.objects.get(course=course, user=learner)
        self.assertEqual(enrollment.status, CourseEnrollment.STATUS_ACTIVE)
        self.assertIsNone(enrollment.tenant_id)
        self.assertIsNone(enrollment.student_id)

    def test_open_learning_pages_redirect_from_tenant_to_platform_root(self):
        response = self.client.get(
            '/lms/marketplace/',
            HTTP_HOST=self.tenant.hostname,
        )

        self.assertRedirects(
            response,
            'http://localhost/lms/marketplace/',
            fetch_redirect_response=False,
        )
        register_response = self.client.get(
            '/lms/register/',
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertRedirects(
            register_response,
            'http://localhost/lms/register/',
            fetch_redirect_response=False,
        )
        post_response = self.client.post(
            '/lms/register/',
            {},
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(post_response.status_code, 403)

    def test_school_sidebar_links_to_open_learning(self):
        self.client.force_login(self.admin)

        response = self.client.get('/lms/manage/', HTTP_HOST=self.tenant.hostname)

        self.assertContains(response, 'Explore Open Learning')
        self.assertContains(response, 'href="/lms/marketplace/"')

    def test_login_returns_to_requested_lms_page_and_rejects_external_redirects(self):
        profile, _ = Profile.objects.get_or_create(user=self.admin)
        profile.is_approved = True
        profile.save()

        lms_response = self.client.post(
            '/login/?next=/lms/manage/',
            {
                'username': 'lms-admin',
                'password': 'pass',
                'next': '/lms/manage/',
            },
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertRedirects(
            lms_response,
            '/lms/manage/',
            fetch_redirect_response=False,
        )

        self.client.logout()
        unsafe_response = self.client.post(
            '/login/',
            {
                'username': 'lms-admin',
                'password': 'pass',
                'next': 'https://example.com/',
            },
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertRedirects(
            unsafe_response,
            '/',
            fetch_redirect_response=False,
        )

    def test_instructor_approval_enrolments_are_scoped_to_the_course_owner(self):
        instructor_user = get_user_model().objects.create_user(
            username='approval-instructor',
            password='ApprovalInstructorPass123!',
        )
        instructor = IndependentInstructorProfile.objects.create(
            user=instructor_user,
            verification_status=IndependentInstructorProfile.STATUS_APPROVED,
        )
        course = CourseOffering.objects.create(
            owner_scope=CourseOffering.SCOPE_INDEPENDENT,
            independent_instructor=instructor,
            title='Approval Algebra',
            enrollment_policy=CourseOffering.ENROLLMENT_APPROVAL,
            is_published=True,
        )
        learner = get_user_model().objects.create_user(
            username='approval-learner',
            password='ApprovalLearnerPass123!',
        )
        OpenLearningAccount.objects.create(user=learner)

        self.client.force_login(learner)
        response = self.client.post(
            f'/lms/open/{course.pk}/enroll/',
            HTTP_HOST='testserver',
        )
        self.assertRedirects(
            response,
            f'/lms/open/{course.pk}/',
            fetch_redirect_response=False,
        )
        enrollment = CourseEnrollment.objects.get(course=course, user=learner)
        self.assertEqual(enrollment.status, CourseEnrollment.STATUS_PENDING)

        other_instructor = get_user_model().objects.create_user(
            username='other-instructor',
            password='OtherInstructorPass123!',
        )
        IndependentInstructorProfile.objects.create(
            user=other_instructor,
            verification_status=IndependentInstructorProfile.STATUS_APPROVED,
        )
        self.client.force_login(other_instructor)
        denied_response = self.client.get(
            f'/lms/instructor/courses/{course.pk}/enrollments/',
            HTTP_HOST='testserver',
        )
        self.assertEqual(denied_response.status_code, 404)

        self.client.force_login(instructor_user)
        response = self.client.post(
            f'/lms/instructor/courses/{course.pk}/enrollments/',
            {'enrollment_id': enrollment.pk, 'action': 'approve'},
            HTTP_HOST='testserver',
        )
        self.assertRedirects(
            response,
            f'/lms/instructor/courses/{course.pk}/enrollments/',
            fetch_redirect_response=False,
        )
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, CourseEnrollment.STATUS_ACTIVE)
        self.assertEqual(enrollment.reviewed_by, instructor_user)

    def test_root_lms_landing_page_is_public(self):
        response = self.client.get('/lms/', HTTP_HOST='testserver')

        self.assertRedirects(
            response,
            '/lms/marketplace/',
            fetch_redirect_response=False,
        )

    def test_teacher_builds_course_content_and_student_submits_and_receives_grade(self):
        self.client.force_login(self.teacher_user)
        module_response = self.client.post(
            f'/lms/courses/{self.course.pk}/modules/create/',
            {
                'title': 'Week One',
                'description': 'Foundational work.',
                'week_number': 1,
                'order': 0,
                'is_published': 'on',
            },
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(module_response.status_code, 302)
        module = CourseModule.objects.get(course=self.course)

        lesson_response = self.client.post(
            f'/lms/courses/{self.course.pk}/lessons/create/',
            {
                'module': module.pk,
                'title': 'Introduction',
                'lesson_type': CourseLesson.TYPE_TEXT,
                'body': 'Learn the basic concepts.',
                'external_url': '',
                'duration_minutes': 10,
                'order': 0,
                'is_published': 'on',
            },
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(lesson_response.status_code, 302)
        lesson = CourseLesson.objects.get(course=self.course)

        self.client.force_login(self.student_user)
        response = self.client.get(
            f'/lms/courses/{self.course.pk}/',
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertContains(response, 'Learn the basic concepts.')
        progress_response = self.client.post(
            f'/lms/courses/{self.course.pk}/lessons/{lesson.pk}/complete/',
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(progress_response.status_code, 302)
        self.assertTrue(
            LessonProgress.objects.filter(
                course=self.course,
                lesson=lesson,
                user=self.student_user,
            ).exists()
        )

        self.client.force_login(self.teacher_user)
        assignment_response = self.client.post(
            f'/lms/courses/{self.course.pk}/assignments/create/',
            {
                'title': 'Practice work',
                'instructions': 'Explain your method.',
                'module': module.pk,
                'due_at': '',
                'max_score': '20',
                'is_published': 'on',
            },
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(assignment_response.status_code, 302)
        assignment = CourseAssignment.objects.get(course=self.course)

        self.client.force_login(self.student_user)
        submission_response = self.client.post(
            f'/lms/courses/{self.course.pk}/assignments/{assignment.pk}/',
            {'answer_text': 'I used the distributive property.', 'external_url': ''},
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(submission_response.status_code, 302)
        submission = AssignmentSubmission.objects.get(assignment=assignment, user=self.student_user)

        self.client.force_login(self.teacher_user)
        grade_response = self.client.post(
            f'/lms/courses/{self.course.pk}/submissions/{submission.pk}/grade/',
            {'score': '18', 'feedback': 'Clear explanation.'},
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(grade_response.status_code, 302)
        submission.refresh_from_db()
        self.assertEqual(str(submission.score), '18.00')
        self.assertEqual(submission.feedback, 'Clear explanation.')

    def test_quiz_is_auto_marked_and_linked_cbt_stays_within_school_course(self):
        self.client.force_login(self.teacher_user)
        quiz_response = self.client.post(
            f'/lms/courses/{self.course.pk}/quizzes/create/',
            {'title': 'Quick check', 'description': 'Choose the correct answer.'},
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(quiz_response.status_code, 302)
        quiz = CourseQuiz.objects.get(course=self.course)
        question_response = self.client.post(
            f'/lms/courses/{self.course.pk}/quizzes/{quiz.pk}/questions/create/',
            {
                'prompt': 'What is 1 + 1?',
                'options': '1\n2\n3',
                'correct_option': 2,
                'marks': '2',
            },
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(question_response.status_code, 302)
        question = CourseQuizQuestion.objects.get(quiz=quiz)
        correct_option = CourseQuizOption.objects.get(question=question, is_correct=True)

        publish_response = self.client.post(
            f'/lms/courses/{self.course.pk}/quizzes/{quiz.pk}/edit/',
            {
                'title': 'Quick check',
                'description': 'Choose the correct answer.',
                'opens_at': '',
                'closes_at': '',
                'duration_minutes': '',
                'is_published': 'on',
            },
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(publish_response.status_code, 302)

        self.client.force_login(self.student_user)
        take_url = f'/lms/courses/{self.course.pk}/quizzes/{quiz.pk}/take/'
        self.assertEqual(self.client.get(take_url, HTTP_HOST=self.tenant.hostname).status_code, 200)
        submit_response = self.client.post(
            take_url,
            {f'question_{question.pk}': correct_option.pk},
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(submit_response.status_code, 302)
        attempt = CourseQuizAttempt.objects.get(quiz=quiz, user=self.student_user)
        self.assertEqual(attempt.status, CourseQuizAttempt.STATUS_SUBMITTED)
        self.assertEqual(str(attempt.score), '2.00')
        self.assertTrue(CourseQuizAnswer.objects.filter(attempt=attempt, is_correct=True).exists())

        exam = CBTExam.objects.create(
            tenant=self.tenant,
            name='Course CBT',
            exam_mode=CBTExam.REAL,
            subject=self.subject,
            school_class=self.school_class,
            term=self.term,
            is_active=True,
            is_published=True,
        )
        self.client.force_login(self.teacher_user)
        link_response = self.client.post(
            f'/lms/courses/{self.course.pk}/cbt/create/',
            {'course_exam': exam.pk, 'title': 'End of module CBT', 'due_at': ''},
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(link_response.status_code, 302)
        real_link = CourseCBTLink.objects.get(course=self.course, course_exam=exam)

        practice_exam = CBTExam.objects.create(
            tenant=self.tenant,
            name='Course practice quiz',
            exam_mode=CBTExam.PRACTICE,
            subject=self.subject,
            school_class=self.school_class,
            term=self.term,
            is_active=True,
            is_published=True,
        )
        practice_link_response = self.client.post(
            f'/lms/courses/{self.course.pk}/cbt/create/',
            {'course_exam': practice_exam.pk, 'title': 'Practice quiz', 'due_at': ''},
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(practice_link_response.status_code, 302)
        practice_link = CourseCBTLink.objects.get(
            course=self.course,
            course_exam=practice_exam,
        )

        self.client.force_login(self.student_user)
        practice_start_response = self.client.get(
            reverse(
                'lms:course_cbt_start',
                kwargs={'course_pk': self.course.pk, 'link_pk': practice_link.pk},
            ),
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertRedirects(
            practice_start_response,
            reverse('cbt:practice_exam_start', kwargs={'pk': practice_exam.pk}),
            fetch_redirect_response=False,
        )
        real_start_response = self.client.get(
            reverse(
                'lms:course_cbt_start',
                kwargs={'course_pk': self.course.pk, 'link_pk': real_link.pk},
            ),
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertRedirects(
            real_start_response,
            reverse('student_cbt:exam_start', kwargs={'pk': exam.pk}),
            fetch_redirect_response=False,
        )

    def test_external_live_class_tracks_student_checkin_and_teacher_attendance(self):
        starts_at = timezone.localtime() - timedelta(minutes=5)
        ends_at = starts_at + timedelta(hours=1)
        self.client.force_login(self.teacher_user)
        response = self.client.post(
            f'/lms/courses/{self.course.pk}/live-classes/create/',
            {
                'title': 'Weekly lesson',
                'description': 'Live session via external provider.',
                'meeting_mode': CourseLiveClass.MODE_EXTERNAL,
                'provider': 'Example Meet',
                'join_url': 'https://meet.example.org/class',
                'recording_url': '',
                'starts_at': starts_at.strftime('%Y-%m-%dT%H:%M'),
                'ends_at': ends_at.strftime('%Y-%m-%dT%H:%M'),
                'status': CourseLiveClass.STATUS_SCHEDULED,
            },
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(response.status_code, 302)
        live_class = CourseLiveClass.objects.get(course=self.course)
        self.assertEqual(live_class.meeting_mode, CourseLiveClass.MODE_EXTERNAL)
        self.assertTrue(CoursePost.objects.filter(course=self.course, post_type=CoursePost.TYPE_ANNOUNCEMENT).exists())

        self.client.force_login(self.student_user)
        response = self.client.post(
            f'/lms/courses/{self.course.pk}/live-classes/{live_class.pk}/join/',
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(response.status_code, 200)
        attendance = LiveClassAttendance.objects.get(live_class=live_class, user=self.student_user)
        self.assertEqual(attendance.join_count, 1)

        self.client.force_login(self.teacher_user)
        response = self.client.post(
            f'/lms/courses/{self.course.pk}/live-classes/{live_class.pk}/attendance/{self.course.enrollments.get(user=self.student_user).pk}/',
            {'status': LiveClassAttendance.STATUS_ABSENT},
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(response.status_code, 302)
        attendance.refresh_from_db()
        self.assertEqual(attendance.status, LiveClassAttendance.STATUS_ABSENT)

    def test_virtual_class_form_explains_optional_recording_link(self):
        self.client.force_login(self.teacher_user)

        response = self.client.get(
            f'/lms/courses/{self.course.pk}/live-classes/create/',
            HTTP_HOST=self.tenant.hostname,
        )

        self.assertContains(response, 'Recording/replay link (optional)')
        self.assertContains(response, 'Daarul Portal does not record or host classes')
        self.assertContains(response, 'Leave this blank if no recording exists')

    @override_settings(LMS_JITSI_CONFIGURED=False)
    def test_unconfigured_portal_class_shows_setup_instructions_instead_of_looping(self):
        starts_at = timezone.localtime() - timedelta(minutes=5)
        live_class = CourseLiveClass.objects.create(
            tenant=self.tenant,
            course=self.course,
            title='Classroom needing setup',
            meeting_mode=CourseLiveClass.MODE_PORTAL,
            starts_at=starts_at,
            ends_at=starts_at + timedelta(hours=1),
            created_by=self.teacher_user,
        )
        self.client.force_login(self.teacher_user)

        schedule_response = self.client.get(
            f'/lms/courses/{self.course.pk}/live-classes/',
            HTTP_HOST=self.tenant.hostname,
        )
        join_response = self.client.post(
            f'/lms/courses/{self.course.pk}/live-classes/{live_class.pk}/join/',
            HTTP_HOST=self.tenant.hostname,
        )

        self.assertContains(schedule_response, 'The in-portal video service is not configured')
        self.assertEqual(join_response.status_code, 200)
        self.assertContains(join_response, 'Self-hosted virtual classroom is not configured')
        self.assertContains(join_response, 'external HTTPS meeting link')

    @override_settings(
        LMS_JITSI_DOMAIN='meet.example.test',
        LMS_JITSI_APP_ID='daarul-test',
        LMS_JITSI_APP_SECRET='test-signing-secret',
        LMS_JITSI_CONFIGURED=True,
    )
    def test_portal_virtual_class_embeds_signed_room_for_teacher_and_enrolled_student(self):
        starts_at = timezone.localtime() - timedelta(minutes=5)
        ends_at = starts_at + timedelta(hours=1)
        self.client.force_login(self.teacher_user)
        create_response = self.client.post(
            f'/lms/courses/{self.course.pk}/live-classes/create/',
            {
                'title': 'Portal classroom',
                'description': 'Live class hosted in Daarul Portal.',
                'meeting_mode': CourseLiveClass.MODE_PORTAL,
                'provider': '',
                'join_url': '',
                'recording_url': '',
                'starts_at': starts_at.strftime('%Y-%m-%dT%H:%M'),
                'ends_at': ends_at.strftime('%Y-%m-%dT%H:%M'),
                'status': CourseLiveClass.STATUS_SCHEDULED,
            },
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(create_response.status_code, 302)
        live_class = CourseLiveClass.objects.get(title='Portal classroom')
        self.assertFalse(live_class.join_url)
        self.assertTrue(live_class.room_id)

        teacher_response = self.client.post(
            f'/lms/courses/{self.course.pk}/live-classes/{live_class.pk}/join/',
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertContains(teacher_response, 'jitsi-meet')
        teacher_token = teacher_response.context['video_config']['token']
        teacher_payload = json.loads(base64.urlsafe_b64decode(
            teacher_token.split('.')[1]
            + '=' * (-len(teacher_token.split('.')[1]) % 4),
        ))
        self.assertTrue(teacher_payload['context']['user']['moderator'])

        self.client.force_login(self.student_user)
        student_response = self.client.post(
            f'/lms/courses/{self.course.pk}/live-classes/{live_class.pk}/join/',
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertContains(student_response, 'jitsi-meet')
        student_token = student_response.context['video_config']['token']
        student_payload = json.loads(base64.urlsafe_b64decode(
            student_token.split('.')[1]
            + '=' * (-len(student_token.split('.')[1]) % 4),
        ))
        self.assertFalse(student_payload['context']['user']['moderator'])
        self.assertFalse(
            LiveClassAttendance.objects.filter(
                live_class=live_class,
                user=self.student_user,
            ).exists(),
        )
        checkin_response = self.client.post(
            f'/lms/courses/{self.course.pk}/live-classes/{live_class.pk}/attendance/check-in/',
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(checkin_response.status_code, 200)
        self.assertTrue(
            LiveClassAttendance.objects.filter(
                live_class=live_class,
                user=self.student_user,
            ).exists(),
        )

    @override_settings(LMS_COURSE_STORAGE_CONFIGURED=False)
    def test_course_file_upload_requires_private_cloud_storage(self):
        module = CourseModule.objects.create(
            course=self.course,
            tenant=self.tenant,
            title='File upload test',
        )
        lesson = CourseLesson.objects.create(
            course=self.course,
            tenant=self.tenant,
            module=module,
            title='File upload test lesson',
            lesson_type=CourseLesson.TYPE_TEXT,
            body='Test lesson.',
            is_published=True,
        )
        form = LearningResourceForm(
            data={
                'lesson': lesson.pk,
                'title': 'Lesson notes',
                'resource_type': LearningResource.TYPE_DOCUMENT,
                'description': '',
                'external_url': '',
            },
            files={'file': SimpleUploadedFile('notes.pdf', b'sample notes')},
            course=self.course,
        )

        self.assertFalse(form.is_valid())
        self.assertIn('not configured', str(form.errors).lower())

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_guardian_email_verification_and_school_approval_open_only_the_ward_portal(self):
        self.student.guardian_name = 'Registered Guardian'
        self.student.guardian_email = 'guardian@example.com'
        self.student.save()
        guardian = get_user_model().objects.create_user(
            username='ward-guardian',
            email='guardian@example.com',
            password='GuardianPass123!',
        )
        self.client.force_login(guardian)

        response = self.client.post(
            '/lms/guardian/request/',
            {'admission_no': self.student.admission_no},
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(response.status_code, 302)
        access_request = GuardianAccessRequest.objects.get(user=guardian, student=self.student)
        self.assertEqual(access_request.status, GuardianAccessRequest.STATUS_PENDING)
        code = re.search(r'\b(\d{6})\b', mail.outbox[-1].body).group(1)

        response = self.client.post(
            f'/lms/guardian/verify/{access_request.pk}/',
            {'code': code},
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(response.status_code, 302)
        access_request.refresh_from_db()
        self.assertEqual(access_request.status, GuardianAccessRequest.STATUS_VERIFIED)

        self.client.force_login(guardian)
        denied_before_approval = self.client.post(
            f'/lms/guardian/wards/{self.student.pk}/select/',
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(denied_before_approval.status_code, 404)

        self.client.force_login(self.admin)
        response = self.client.post(
            f'/lms/guardian/review/{access_request.pk}/',
            {'action': 'approve'},
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            GuardianWardAccess.objects.filter(
                tenant=self.tenant,
                user=guardian,
                student=self.student,
                is_active=True,
            ).exists()
        )

        self.client.force_login(guardian)
        response = self.client.post(
            f'/lms/guardian/wards/{self.student.pk}/select/',
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(response.status_code, 302)
        response = self.client.get('/students/portal/dashboard/', HTTP_HOST=self.tenant.hostname)
        self.assertContains(response, 'LMS-S-1')
        self.assertContains(response, 'approved guardian access')

        unrelated_student = Student.objects.create(
            tenant=self.tenant,
            admission_no='LMS-S-OTHER',
            surname='Other',
            student_class=self.school_class,
        )
        response = self.client.post(
            f'/lms/guardian/wards/{unrelated_student.pk}/select/',
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(response.status_code, 404)

        grant = GuardianWardAccess.objects.get(user=guardian, student=self.student)
        self.client.force_login(self.admin)
        revoke_response = self.client.post(
            f'/lms/guardian/review/access/{grant.pk}/revoke/',
            HTTP_HOST=self.tenant.hostname,
        )
        self.assertEqual(revoke_response.status_code, 302)
        self.client.force_login(guardian)
        revoked_response = self.client.get('/students/portal/dashboard/', HTTP_HOST=self.tenant.hostname)
        self.assertEqual(revoked_response.status_code, 302)
        self.assertNotIn('guardian_portal_student_id', self.client.session)
