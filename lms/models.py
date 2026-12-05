from django.core.exceptions import ValidationError
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import models
from django.db.models import Q
from django.utils import timezone
import uuid

from exams.models import ClassSubject, Term
from settingsapp.models import TenantModel
from settingsapp.tenant_utils import get_current_tenant
from .storage import PrivateCourseStorage


class OpenLearningAccount(models.Model):
    """Marks a user as enabled for the independent learning environment."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='open_learning_account',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f'Open learning access for {self.user}'


class IndependentInstructorProfile(models.Model):
    STATUS_PENDING = 'pending'
    STATUS_APPROVED = 'approved'
    STATUS_REJECTED = 'rejected'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending review'),
        (STATUS_APPROVED, 'Approved'),
        (STATUS_REJECTED, 'Rejected'),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='independent_instructor_profile',
    )
    bio = models.TextField(blank=True)
    qualifications = models.TextField(blank=True)
    verification_status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
    )
    applied_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_independent_instructors',
    )
    review_notes = models.TextField(blank=True)

    class Meta:
        ordering = ['verification_status', 'user__username']

    @property
    def is_approved(self):
        return self.verification_status == self.STATUS_APPROVED

    def __str__(self):
        return f'{self.user} ({self.get_verification_status_display()})'


class CourseOffering(TenantModel):
    """A course owned by either one school or one independent instructor."""

    SCOPE_SCHOOL = 'school'
    SCOPE_INDEPENDENT = 'independent'
    OWNER_SCOPE_CHOICES = [
        (SCOPE_SCHOOL, 'School'),
        (SCOPE_INDEPENDENT, 'Independent instructor'),
    ]
    ENROLLMENT_OPEN = 'open'
    ENROLLMENT_APPROVAL = 'approval'
    ENROLLMENT_POLICY_CHOICES = [
        (ENROLLMENT_OPEN, 'Open enrolment'),
        (ENROLLMENT_APPROVAL, 'Instructor approval required'),
    ]

    owner_scope = models.CharField(
        max_length=16,
        choices=OWNER_SCOPE_CHOICES,
        default=SCOPE_SCHOOL,
    )
    class_subject = models.ForeignKey(
        ClassSubject,
        on_delete=models.PROTECT,
        related_name='lms_course_offerings',
        null=True,
        blank=True,
    )
    term = models.ForeignKey(
        Term,
        on_delete=models.PROTECT,
        related_name='lms_course_offerings',
        null=True,
        blank=True,
    )
    independent_instructor = models.ForeignKey(
        IndependentInstructorProfile,
        on_delete=models.PROTECT,
        related_name='courses',
        null=True,
        blank=True,
    )
    title = models.CharField(max_length=180, blank=True)
    description = models.TextField(blank=True)
    category = models.CharField(max_length=120, blank=True)
    enrollment_policy = models.CharField(
        max_length=16,
        choices=ENROLLMENT_POLICY_CHOICES,
        default=ENROLLMENT_OPEN,
    )
    is_published = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_courses_created',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['term__academic_year', 'term__name', 'class_subject__school_class__class_name', 'class_subject__subject__name']
        constraints = [
            models.UniqueConstraint(
                fields=['tenant', 'class_subject', 'term'],
                name='lms_unique_offering_class_subject_term',
                condition=Q(owner_scope='school'),
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        owner_scope='school',
                        tenant__isnull=False,
                        class_subject__isnull=False,
                        term__isnull=False,
                        independent_instructor__isnull=True,
                    )
                    | Q(
                        owner_scope='independent',
                        tenant__isnull=True,
                        class_subject__isnull=True,
                        term__isnull=True,
                        independent_instructor__isnull=False,
                    )
                ),
                name='lms_course_scope_has_matching_owner',
            ),
        ]

    def clean(self):
        errors = {}
        if self.owner_scope == self.SCOPE_SCHOOL:
            if not self.tenant_id:
                errors['tenant'] = 'A school must be selected for this course.'
            if not self.class_subject_id:
                errors['class_subject'] = 'A class subject is required for a school course.'
            if not self.term_id:
                errors['term'] = 'An academic term is required for a school course.'
            if self.independent_instructor_id:
                errors['independent_instructor'] = 'School courses cannot have an independent instructor owner.'

        if self.owner_scope == self.SCOPE_INDEPENDENT:
            if self.tenant_id:
                errors['tenant'] = 'Independent courses cannot belong to a school tenant.'
            if self.class_subject_id or self.term_id:
                errors['class_subject'] = 'Independent courses cannot use school class or term records.'
            if not self.independent_instructor_id:
                errors['independent_instructor'] = 'An independent instructor is required.'
            if not (self.title or '').strip():
                errors['title'] = 'Independent courses need a course title.'

        if self.owner_scope == self.SCOPE_SCHOOL and self.tenant_id and self.class_subject_id:
            class_subject = ClassSubject._base_manager.select_related(
                'school_class',
                'subject',
            ).filter(pk=self.class_subject_id).first()
            if class_subject is None:
                errors['class_subject'] = 'Select a valid class subject.'
            elif class_subject.tenant_id != self.tenant_id:
                errors['class_subject'] = 'The class subject must belong to this school.'
            elif class_subject.school_class.tenant_id != self.tenant_id:
                errors['class_subject'] = 'The assigned class must belong to this school.'
            elif class_subject.subject.tenant_id != self.tenant_id:
                errors['class_subject'] = 'The subject must belong to this school.'

        if self.owner_scope == self.SCOPE_SCHOOL and self.tenant_id and self.term_id:
            term = Term._base_manager.filter(pk=self.term_id).first()
            if term is None:
                errors['term'] = 'Select a valid academic term.'
            elif term.tenant_id != self.tenant_id:
                errors['term'] = 'The academic term must belong to this school.'

        if self.owner_scope == self.SCOPE_INDEPENDENT and self.independent_instructor_id:
            instructor = IndependentInstructorProfile._base_manager.filter(
                pk=self.independent_instructor_id,
            ).first()
            if instructor is None:
                errors['independent_instructor'] = 'Select a valid instructor.'
            elif self.is_published and not instructor.is_approved:
                errors['is_published'] = 'Only approved instructors can publish courses.'

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.owner_scope == self.SCOPE_SCHOOL and self.tenant_id is None:
            self.tenant = get_current_tenant()
        elif self.owner_scope == self.SCOPE_INDEPENDENT:
            self.tenant = None
        self.full_clean()
        return super().save(*args, **kwargs)

    @property
    def display_title(self):
        if (self.title or '').strip():
            return self.title
        if self.owner_scope == self.SCOPE_INDEPENDENT:
            return self.category or 'Untitled course'
        return (
            f'{self.class_subject.subject.name} - '
            f'{self.class_subject.school_class.class_name} - '
            f'{self.term.display_name} ({self.term.academic_year})'
        )

    def __str__(self):
        return self.display_title


class CourseEnrollment(TenantModel):
    STATUS_PENDING = 'pending'
    STATUS_ACTIVE = 'active'
    STATUS_REJECTED = 'rejected'
    STATUS_WITHDRAWN = 'withdrawn'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending approval'),
        (STATUS_ACTIVE, 'Enrolled'),
        (STATUS_REJECTED, 'Rejected'),
        (STATUS_WITHDRAWN, 'Withdrawn'),
    ]

    course = models.ForeignKey(
        CourseOffering,
        on_delete=models.CASCADE,
        related_name='enrollments',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='lms_enrollments',
    )
    student = models.ForeignKey(
        'students.Student',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_enrollments',
    )
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
    )
    enrolled_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_lms_enrollments',
    )

    class Meta:
        ordering = ['-enrolled_at']
        constraints = [
            models.UniqueConstraint(
                fields=['course', 'user'],
                name='lms_unique_course_user_enrollment',
            ),
        ]

    def clean(self):
        errors = {}
        course = CourseOffering._base_manager.filter(pk=self.course_id).first()
        if course is None:
            errors['course'] = 'Select a valid course.'
        elif self.tenant_id != course.tenant_id:
            errors['tenant'] = 'The enrolment must belong to the course owner scope.'
        elif course.owner_scope == CourseOffering.SCOPE_INDEPENDENT and self.student_id:
            errors['student'] = 'Independent course enrolments do not use school student records.'
        elif course.owner_scope == CourseOffering.SCOPE_SCHOOL:
            if not self.student_id:
                errors['student'] = 'A school student record is required.'
            else:
                from students.models import Student

                student = Student._base_manager.filter(pk=self.student_id).first()
                if student is None:
                    errors['student'] = 'Select a valid student record.'
                elif student.tenant_id != course.tenant_id:
                    errors['student'] = 'The student must belong to this school.'
                elif student.user_id != self.user_id:
                    errors['user'] = 'The enrolment user must match the student account.'
                elif (
                    not course.class_subject_id
                    or student.student_class_id != course.class_subject.school_class_id
                ):
                    errors['student'] = 'The student must be assigned to this course class.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.course_id:
            course = CourseOffering._base_manager.filter(pk=self.course_id).first()
            if course is not None:
                self.tenant_id = course.tenant_id
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.user} enrolled in {self.course}'


class CourseScopedModel(TenantModel):
    course = models.ForeignKey(
        CourseOffering,
        on_delete=models.CASCADE,
        related_name='%(class)s_records',
    )

    class Meta:
        abstract = True

    def clean(self):
        super().clean()
        if self.course_id:
            course = CourseOffering._base_manager.filter(pk=self.course_id).first()
            if course and self.tenant_id != course.tenant_id:
                raise ValidationError({'tenant': 'This record must use the course owner scope.'})

    def save(self, *args, **kwargs):
        if self.course_id:
            course = CourseOffering._base_manager.filter(pk=self.course_id).first()
            if course:
                self.tenant_id = course.tenant_id
        self.full_clean()
        return super().save(*args, **kwargs)


class CourseModule(CourseScopedModel):
    title = models.CharField(max_length=180)
    description = models.TextField(blank=True)
    week_number = models.PositiveSmallIntegerField(null=True, blank=True)
    order = models.PositiveIntegerField(default=0)
    is_published = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', 'id']
        constraints = [
            models.UniqueConstraint(fields=['course', 'order'], name='lms_unique_module_order'),
        ]

    def __str__(self):
        return self.title


class CourseLesson(CourseScopedModel):
    TYPE_TEXT = 'text'
    TYPE_VIDEO = 'video'
    TYPE_AUDIO = 'audio'
    TYPE_DOCUMENT = 'document'
    TYPE_EXTERNAL = 'external'
    TYPE_CHOICES = [
        (TYPE_TEXT, 'Text lesson'),
        (TYPE_VIDEO, 'Video link'),
        (TYPE_AUDIO, 'Audio link'),
        (TYPE_DOCUMENT, 'Document link'),
        (TYPE_EXTERNAL, 'External lesson'),
    ]

    module = models.ForeignKey(CourseModule, on_delete=models.CASCADE, related_name='lessons')
    title = models.CharField(max_length=180)
    lesson_type = models.CharField(max_length=16, choices=TYPE_CHOICES, default=TYPE_TEXT)
    body = models.TextField(blank=True)
    external_url = models.URLField(blank=True)
    duration_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    order = models.PositiveIntegerField(default=0)
    is_published = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['order', 'id']
        constraints = [
            models.UniqueConstraint(fields=['module', 'order'], name='lms_unique_lesson_order'),
        ]

    def clean(self):
        super().clean()
        if self.module_id:
            module = CourseModule._base_manager.filter(pk=self.module_id).first()
            if module and module.course_id != self.course_id:
                raise ValidationError({'module': 'The lesson module must belong to this course.'})

    def __str__(self):
        return self.title


class LearningResource(CourseScopedModel):
    TYPE_DOCUMENT = 'document'
    TYPE_IMAGE = 'image'
    TYPE_AUDIO = 'audio'
    TYPE_VIDEO = 'video'
    TYPE_LINK = 'link'
    TYPE_CHOICES = [
        (TYPE_DOCUMENT, 'Document link'),
        (TYPE_IMAGE, 'Image link'),
        (TYPE_AUDIO, 'Audio link'),
        (TYPE_VIDEO, 'Video link'),
        (TYPE_LINK, 'External link'),
    ]

    lesson = models.ForeignKey(CourseLesson, on_delete=models.CASCADE, related_name='resources')
    title = models.CharField(max_length=180)
    resource_type = models.CharField(max_length=16, choices=TYPE_CHOICES, default=TYPE_LINK)
    description = models.TextField(blank=True)
    external_url = models.URLField(blank=True)
    file = models.FileField(
        storage=PrivateCourseStorage(),
        upload_to='resources/',
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']

    def clean(self):
        super().clean()
        if self.lesson_id:
            lesson = CourseLesson._base_manager.filter(pk=self.lesson_id).first()
            if lesson and lesson.course_id != self.course_id:
                raise ValidationError({'lesson': 'The resource lesson must belong to this course.'})

    def __str__(self):
        return self.title


class LessonProgress(CourseScopedModel):
    lesson = models.ForeignKey(CourseLesson, on_delete=models.CASCADE, related_name='progress_records')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='lms_lesson_progress')
    completed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['lesson', 'user'], name='lms_unique_lesson_user_progress'),
        ]

    def clean(self):
        super().clean()
        if self.lesson_id:
            lesson = CourseLesson._base_manager.filter(pk=self.lesson_id).first()
            if lesson and lesson.course_id != self.course_id:
                raise ValidationError({'lesson': 'The completed lesson must belong to this course.'})


class CourseAssignment(CourseScopedModel):
    title = models.CharField(max_length=180)
    instructions = models.TextField()
    module = models.ForeignKey(
        CourseModule,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assignments',
    )
    due_at = models.DateTimeField(null=True, blank=True)
    max_score = models.DecimalField(max_digits=7, decimal_places=2, default=100)
    is_published = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_assignments_created',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['due_at', '-created_at']

    def clean(self):
        super().clean()
        if self.max_score is not None and self.max_score <= 0:
            raise ValidationError({'max_score': 'The maximum score must be greater than zero.'})
        if self.module_id:
            module = CourseModule._base_manager.filter(pk=self.module_id).first()
            if module and module.course_id != self.course_id:
                raise ValidationError({'module': 'The assignment module must belong to this course.'})

    def __str__(self):
        return self.title


class AssignmentSubmission(CourseScopedModel):
    assignment = models.ForeignKey(CourseAssignment, on_delete=models.CASCADE, related_name='submissions')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='lms_submissions')
    answer_text = models.TextField(blank=True)
    external_url = models.URLField(blank=True)
    attachment = models.FileField(
        storage=PrivateCourseStorage(),
        upload_to='submissions/',
        blank=True,
    )
    submitted_at = models.DateTimeField(auto_now=True)
    score = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    feedback = models.TextField(blank=True)
    graded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_submissions_graded',
    )
    graded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['assignment', 'user'], name='lms_unique_assignment_user_submission'),
        ]

    def clean(self):
        super().clean()
        if self.assignment_id:
            assignment = CourseAssignment._base_manager.filter(pk=self.assignment_id).first()
            if assignment and assignment.course_id != self.course_id:
                raise ValidationError({'assignment': 'The submission assignment must belong to this course.'})
            if assignment and self.score is not None and self.score > assignment.max_score:
                raise ValidationError({'score': 'The score cannot exceed the assignment maximum.'})
        if (
            not (self.answer_text or '').strip()
            and not (self.external_url or '').strip()
            and not self.attachment
        ):
            raise ValidationError('Provide written work, a file, or an external submission link.')


class CoursePost(CourseScopedModel):
    TYPE_ANNOUNCEMENT = 'announcement'
    TYPE_DISCUSSION = 'discussion'
    TYPE_CHOICES = [
        (TYPE_ANNOUNCEMENT, 'Announcement'),
        (TYPE_DISCUSSION, 'Discussion'),
    ]

    post_type = models.CharField(max_length=16, choices=TYPE_CHOICES)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='lms_posts')
    title = models.CharField(max_length=180)
    body = models.TextField()
    is_published = models.BooleanField(default=True)
    is_pinned = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-is_pinned', '-created_at']

    def __str__(self):
        return self.title


class CoursePostReply(CourseScopedModel):
    post = models.ForeignKey(CoursePost, on_delete=models.CASCADE, related_name='replies')
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='lms_post_replies')
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']

    def clean(self):
        super().clean()
        if self.post_id:
            post = CoursePost._base_manager.filter(pk=self.post_id).first()
            if post and post.course_id != self.course_id:
                raise ValidationError({'post': 'The discussion must belong to this course.'})


class CourseDiscussionThread(CourseScopedModel):
    course = models.OneToOneField(
        CourseOffering,
        on_delete=models.CASCADE,
        related_name='discussion_thread',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_discussion_threads_created',
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'Discussion for {self.course}'


class CourseDiscussionMembership(CourseScopedModel):
    thread = models.ForeignKey(
        CourseDiscussionThread,
        on_delete=models.CASCADE,
        related_name='memberships',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='lms_discussion_memberships',
    )
    joined_at = models.DateTimeField(auto_now_add=True)
    last_read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['thread', 'user'],
                name='lms_unique_discussion_thread_user',
            ),
        ]

    def clean(self):
        super().clean()
        if self.thread_id:
            thread = CourseDiscussionThread._base_manager.filter(pk=self.thread_id).first()
            if thread and thread.course_id != self.course_id:
                raise ValidationError({'thread': 'The membership thread must belong to this course.'})


class CourseDiscussionMessage(CourseScopedModel):
    thread = models.ForeignKey(
        CourseDiscussionThread,
        on_delete=models.CASCADE,
        related_name='messages',
    )
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_discussion_messages',
    )
    content = models.TextField(blank=True)
    attachment = models.FileField(
        storage=PrivateCourseStorage(),
        upload_to='discussions/',
        blank=True,
    )
    is_pinned = models.BooleanField(default=False)
    is_deleted = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['created_at', 'id']
        indexes = [
            models.Index(fields=['thread', 'created_at'], name='lms_discussion_msg_time_idx'),
        ]

    def clean(self):
        super().clean()
        if self.thread_id:
            thread = CourseDiscussionThread._base_manager.filter(pk=self.thread_id).first()
            if thread and thread.course_id != self.course_id:
                raise ValidationError({'thread': 'The message thread must belong to this course.'})
        if not self.is_deleted and not (self.content or '').strip() and not self.attachment:
            raise ValidationError('Write a message or attach a file.')


class CourseLiveClass(CourseScopedModel):
    MODE_PORTAL = 'portal'
    MODE_EXTERNAL = 'external'
    MODE_CHOICES = [
        (MODE_PORTAL, 'Daarul virtual classroom'),
        (MODE_EXTERNAL, 'External meeting link'),
    ]
    STATUS_SCHEDULED = 'scheduled'
    STATUS_CANCELLED = 'cancelled'
    STATUS_COMPLETED = 'completed'
    STATUS_CHOICES = [
        (STATUS_SCHEDULED, 'Scheduled'),
        (STATUS_CANCELLED, 'Cancelled'),
        (STATUS_COMPLETED, 'Completed'),
    ]

    title = models.CharField(max_length=180)
    description = models.TextField(blank=True)
    meeting_mode = models.CharField(max_length=12, choices=MODE_CHOICES, default=MODE_PORTAL)
    room_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    provider = models.CharField(max_length=80, blank=True)
    join_url = models.URLField(blank=True)
    recording_url = models.URLField(blank=True)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_SCHEDULED)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_live_classes_created',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['starts_at']

    def clean(self):
        super().clean()
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValidationError({'ends_at': 'The class must end after it starts.'})
        if self.meeting_mode == self.MODE_EXTERNAL and not self.join_url:
            raise ValidationError({'join_url': 'Provide a meeting link for an external class.'})
        if self.join_url and not self.join_url.lower().startswith('https://'):
            raise ValidationError({'join_url': 'Use a secure HTTPS meeting link.'})
        if self.recording_url and not self.recording_url.lower().startswith('https://'):
            raise ValidationError({'recording_url': 'Use a secure HTTPS recording link.'})

    def __str__(self):
        return self.title


class LiveClassAttendance(CourseScopedModel):
    STATUS_PRESENT = 'present'
    STATUS_ABSENT = 'absent'
    STATUS_CHOICES = [
        (STATUS_PRESENT, 'Present'),
        (STATUS_ABSENT, 'Absent'),
    ]

    live_class = models.ForeignKey(CourseLiveClass, on_delete=models.CASCADE, related_name='attendance')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='lms_live_attendance')
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PRESENT)
    first_joined_at = models.DateTimeField(null=True, blank=True)
    last_joined_at = models.DateTimeField(null=True, blank=True)
    join_count = models.PositiveSmallIntegerField(default=1)
    marked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_attendance_marked',
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['live_class', 'user'], name='lms_unique_liveclass_user_attendance'),
        ]

    def clean(self):
        super().clean()
        if self.live_class_id:
            live_class = CourseLiveClass._base_manager.filter(pk=self.live_class_id).first()
            if live_class and live_class.course_id != self.course_id:
                raise ValidationError({'live_class': 'The meeting must belong to this course.'})


class CourseCBTLink(CourseScopedModel):
    course_exam = models.ForeignKey(
        'cbt.CBTExam',
        on_delete=models.CASCADE,
        related_name='lms_course_links',
    )
    title = models.CharField(max_length=180, blank=True)
    due_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_cbt_links_created',
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['course', 'course_exam'], name='lms_unique_course_cbt_exam'),
        ]

    def clean(self):
        super().clean()
        if not self.course_id or not self.course_exam_id:
            return
        from cbt.models import CBTExam

        exam = CBTExam._base_manager.filter(pk=self.course_exam_id).first()
        course = CourseOffering._base_manager.filter(pk=self.course_id).first()
        if exam and course:
            if course.owner_scope != CourseOffering.SCOPE_SCHOOL:
                raise ValidationError({'course': 'School CBT exams can only be linked to school courses.'})
            if exam.tenant_id != course.tenant_id:
                raise ValidationError({'course_exam': 'The CBT exam must belong to the same school.'})
            if course.class_subject_id and exam.subject_id != course.class_subject.subject_id:
                raise ValidationError({'course_exam': 'The CBT exam subject must match this course.'})
            if exam.school_class_id and exam.school_class_id != course.class_subject.school_class_id:
                raise ValidationError({'course_exam': 'The CBT exam class must match this course.'})
            if exam.term_id and exam.term_id != course.term_id:
                raise ValidationError({'course_exam': 'The CBT exam term must match this course.'})


class CourseQuiz(CourseScopedModel):
    title = models.CharField(max_length=180)
    description = models.TextField(blank=True)
    opens_at = models.DateTimeField(null=True, blank=True)
    closes_at = models.DateTimeField(null=True, blank=True)
    duration_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    is_published = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_quizzes_created',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def clean(self):
        super().clean()
        if self.opens_at and self.closes_at and self.closes_at <= self.opens_at:
            raise ValidationError({'closes_at': 'The quiz must close after it opens.'})

    def __str__(self):
        return self.title


class CourseQuizQuestion(CourseScopedModel):
    quiz = models.ForeignKey(CourseQuiz, on_delete=models.CASCADE, related_name='questions')
    prompt = models.TextField()
    order = models.PositiveIntegerField(default=0)
    marks = models.DecimalField(max_digits=6, decimal_places=2, default=1)

    class Meta:
        ordering = ['order', 'id']
        constraints = [
            models.UniqueConstraint(fields=['quiz', 'order'], name='lms_unique_quiz_question_order'),
        ]

    def clean(self):
        super().clean()
        if self.quiz_id:
            quiz = CourseQuiz._base_manager.filter(pk=self.quiz_id).first()
            if quiz and quiz.course_id != self.course_id:
                raise ValidationError({'quiz': 'The question quiz must belong to this course.'})
        if self.marks <= 0:
            raise ValidationError({'marks': 'Question marks must be greater than zero.'})


class CourseQuizOption(CourseScopedModel):
    question = models.ForeignKey(CourseQuizQuestion, on_delete=models.CASCADE, related_name='options')
    text = models.CharField(max_length=512)
    is_correct = models.BooleanField(default=False)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']
        constraints = [
            models.UniqueConstraint(fields=['question', 'order'], name='lms_unique_quiz_option_order'),
        ]

    def clean(self):
        super().clean()
        if self.question_id:
            question = CourseQuizQuestion._base_manager.filter(pk=self.question_id).first()
            if question and question.course_id != self.course_id:
                raise ValidationError({'question': 'The option question must belong to this course.'})


class CourseQuizAttempt(CourseScopedModel):
    STATUS_IN_PROGRESS = 'in_progress'
    STATUS_SUBMITTED = 'submitted'
    STATUS_CHOICES = [
        (STATUS_IN_PROGRESS, 'In progress'),
        (STATUS_SUBMITTED, 'Submitted'),
    ]

    quiz = models.ForeignKey(CourseQuiz, on_delete=models.CASCADE, related_name='attempts')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='lms_quiz_attempts')
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_IN_PROGRESS)
    started_at = models.DateTimeField(default=timezone.now)
    submitted_at = models.DateTimeField(null=True, blank=True)
    score = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    total_marks = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['quiz', 'user'], name='lms_unique_quiz_user_attempt'),
        ]

    def clean(self):
        super().clean()
        if self.quiz_id:
            quiz = CourseQuiz._base_manager.filter(pk=self.quiz_id).first()
            if quiz and quiz.course_id != self.course_id:
                raise ValidationError({'quiz': 'The attempt quiz must belong to this course.'})


class CourseQuizAnswer(CourseScopedModel):
    attempt = models.ForeignKey(CourseQuizAttempt, on_delete=models.CASCADE, related_name='answers')
    question = models.ForeignKey(CourseQuizQuestion, on_delete=models.CASCADE, related_name='answers')
    selected_option = models.ForeignKey(
        CourseQuizOption,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='answers',
    )
    text_answer = models.TextField(blank=True)
    is_correct = models.BooleanField(default=False)
    awarded_marks = models.DecimalField(max_digits=8, decimal_places=2, default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['attempt', 'question'], name='lms_unique_quiz_attempt_answer'),
        ]

    def clean(self):
        super().clean()
        if self.attempt_id:
            attempt = CourseQuizAttempt._base_manager.filter(pk=self.attempt_id).first()
            if attempt and attempt.course_id != self.course_id:
                raise ValidationError({'attempt': 'The quiz attempt must belong to this course.'})
        if self.question_id:
            question = CourseQuizQuestion._base_manager.filter(pk=self.question_id).first()
            if question and question.course_id != self.course_id:
                raise ValidationError({'question': 'The quiz question must belong to this course.'})


class GuardianAccessRequest(TenantModel):
    STATUS_PENDING = 'pending'
    STATUS_VERIFIED = 'verified'
    STATUS_APPROVED = 'approved'
    STATUS_REJECTED = 'rejected'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Email verification pending'),
        (STATUS_VERIFIED, 'School review pending'),
        (STATUS_APPROVED, 'Approved'),
        (STATUS_REJECTED, 'Rejected'),
    ]

    student = models.ForeignKey('students.Student', on_delete=models.CASCADE, related_name='lms_guardian_requests')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='lms_guardian_requests')
    guardian_email = models.EmailField()
    code_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField()
    verification_attempts = models.PositiveSmallIntegerField(default=0)
    verified_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_guardian_requests_reviewed',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def clean(self):
        from students.models import Student

        student = Student._base_manager.filter(pk=self.student_id).first() if self.student_id else None
        if student and self.tenant_id != student.tenant_id:
            raise ValidationError({'tenant': 'Guardian requests must belong to the student’s school.'})
        if student and (self.guardian_email or '').casefold() != (student.guardian_email or '').casefold():
            raise ValidationError({'guardian_email': 'Use the guardian email registered on the student record.'})


class GuardianWardAccess(TenantModel):
    student = models.ForeignKey('students.Student', on_delete=models.CASCADE, related_name='lms_guardian_accesses')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='lms_guardian_wards')
    verified_at = models.DateTimeField()
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_guardian_accesses_approved',
    )
    granted_at = models.DateTimeField(auto_now_add=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['student', 'user'], name='lms_unique_guardian_ward_access'),
        ]

    def clean(self):
        from students.models import Student

        student = Student._base_manager.filter(pk=self.student_id).first() if self.student_id else None
        user = get_user_model()._base_manager.filter(pk=self.user_id).first() if self.user_id else None
        if student and self.tenant_id != student.tenant_id:
            raise ValidationError({'tenant': 'Guardian access must belong to the student’s school.'})
        if student and user and (student.guardian_email or '').casefold() != user.email.casefold():
            raise ValidationError({'user': 'The account email must match the guardian email on the student record.'})
