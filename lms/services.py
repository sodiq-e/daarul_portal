from django.db import transaction

from students.models import Student

from .models import CourseEnrollment, CourseOffering


@transaction.atomic
def sync_school_course_enrollments(course):
    if course.owner_scope != CourseOffering.SCOPE_SCHOOL or not course.is_published:
        return

    students = Student.objects.filter(
        tenant=course.tenant,
        student_class_id=course.class_subject.school_class_id,
        status='active',
        user__isnull=False,
    ).select_related('user')

    for student in students:
        CourseEnrollment.objects.update_or_create(
            course=course,
            user=student.user,
            defaults={
                'tenant': course.tenant,
                'student': student,
                'status': CourseEnrollment.STATUS_ACTIVE,
            },
        )


@transaction.atomic
def sync_student_school_course_enrollments(student):
    if (
        not student.tenant_id
        or not student.student_class_id
        or not student.user_id
        or student.status != 'active'
    ):
        return

    courses = CourseOffering.objects.filter(
        tenant_id=student.tenant_id,
        owner_scope=CourseOffering.SCOPE_SCHOOL,
        class_subject__school_class_id=student.student_class_id,
        is_published=True,
    )
    for course in courses:
        CourseEnrollment.objects.get_or_create(
            course=course,
            user_id=student.user_id,
            defaults={
                'tenant_id': student.tenant_id,
                'student': student,
                'status': CourseEnrollment.STATUS_ACTIVE,
            },
        )
