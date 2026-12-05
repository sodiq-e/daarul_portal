from django.db.models.signals import post_save
from django.dispatch import receiver

from students.models import Student

from .services import sync_student_school_course_enrollments


@receiver(post_save, sender=Student)
def enroll_student_in_published_lms_courses(sender, instance, **kwargs):
    sync_student_school_course_enrollments(instance)
