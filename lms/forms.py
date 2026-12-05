from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm
from django.core.exceptions import ValidationError
from django.conf import settings
from django.db.models import Q

from cbt.models import CBTExam
from exams.models import ClassSubject, Term
from students.models import Student
from .access import teacher_class_subject_filter
from .models import (
    AssignmentSubmission,
    CourseDiscussionMessage,
    CourseAssignment,
    CourseCBTLink,
    CourseLesson,
    CourseLiveClass,
    CourseModule,
    CourseOffering,
    CoursePost,
    CoursePostReply,
    CourseQuiz,
    IndependentInstructorProfile,
    LearningResource,
)


class CourseOfferingForm(forms.ModelForm):
    class Meta:
        model = CourseOffering
        fields = ['class_subject', 'term', 'title', 'description', 'is_published']
        widgets = {
            'class_subject': forms.Select(attrs={'class': 'form-select'}),
            'term': forms.Select(attrs={'class': 'form-select'}),
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 4}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, tenant, teacher=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tenant = tenant
        self.instance.tenant = tenant
        class_subjects = ClassSubject.objects.filter(tenant=tenant)
        if teacher is not None:
            class_subjects = class_subjects.filter(
                teacher_class_subject_filter(teacher, tenant),
            )
        self.fields['class_subject'].queryset = class_subjects.select_related(
            'school_class',
            'subject',
        ).order_by('school_class__class_name', 'subject__name')
        self.fields['class_subject'].label_from_instance = (
            lambda assignment: f'{assignment.school_class} - {assignment.subject}'
        )
        self.fields['term'].queryset = Term.objects.filter(tenant=tenant).order_by(
            '-academic_year', 'name'
        )

    def clean(self):
        cleaned_data = super().clean()
        class_subject = cleaned_data.get('class_subject')
        term = cleaned_data.get('term')
        if class_subject and class_subject.tenant_id != self.tenant.id:
            self.add_error('class_subject', 'Select a class subject from this school.')
        if term and term.tenant_id != self.tenant.id:
            self.add_error('term', 'Select an academic term from this school.')
        return cleaned_data


class IndependentRegistrationForm(UserCreationForm):
    email = forms.EmailField(widget=forms.EmailInput(attrs={'class': 'form-control'}))
    first_name = forms.CharField(max_length=150, widget=forms.TextInput(attrs={'class': 'form-control'}))
    last_name = forms.CharField(max_length=150, widget=forms.TextInput(attrs={'class': 'form-control'}))

    class Meta:
        model = get_user_model()
        fields = ['username', 'email', 'first_name', 'last_name']
        widgets = {
            'username': forms.TextInput(attrs={'class': 'form-control'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')

    def clean_email(self):
        email = self.cleaned_data['email']
        if get_user_model().objects.filter(email__iexact=email).exists():
            raise ValidationError('This email address is already registered. Please log in instead.')
        return email

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data['email']
        user.first_name = self.cleaned_data['first_name']
        user.last_name = self.cleaned_data['last_name']
        user.is_active = True
        if commit:
            user.save()
        return user


class InstructorApplicationForm(forms.ModelForm):
    class Meta:
        model = IndependentInstructorProfile
        fields = ['bio', 'qualifications']
        widgets = {
            'bio': forms.Textarea(attrs={'class': 'form-control', 'rows': 4}),
            'qualifications': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }


class IndependentCourseForm(forms.ModelForm):
    class Meta:
        model = CourseOffering
        fields = ['title', 'category', 'description', 'enrollment_policy', 'is_published']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'category': forms.TextInput(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 5}),
            'enrollment_policy': forms.Select(attrs={'class': 'form-select'}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, instructor, instructor_approved, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.owner_scope = CourseOffering.SCOPE_INDEPENDENT
        self.instance.tenant = None
        self.instance.class_subject = None
        self.instance.term = None
        self.instance.independent_instructor = instructor
        if not instructor_approved:
            self.fields.pop('is_published')

    def clean(self):
        cleaned_data = super().clean()
        if not self.instance.pk and not cleaned_data.get('title', '').strip():
            self.add_error('title', 'Enter a course title.')
        return cleaned_data


class CourseModuleForm(forms.ModelForm):
    class Meta:
        model = CourseModule
        fields = ['title', 'description', 'week_number', 'order', 'is_published']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'week_number': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, course, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.course = course
        self.instance.tenant = course.tenant


class CourseLessonForm(forms.ModelForm):
    class Meta:
        model = CourseLesson
        fields = ['module', 'title', 'lesson_type', 'body', 'external_url', 'duration_minutes', 'order', 'is_published']
        widgets = {
            'module': forms.Select(attrs={'class': 'form-select'}),
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'lesson_type': forms.Select(attrs={'class': 'form-select'}),
            'body': forms.Textarea(attrs={'class': 'form-control', 'rows': 8}),
            'external_url': forms.URLInput(attrs={'class': 'form-control'}),
            'duration_minutes': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, course, **kwargs):
        super().__init__(*args, **kwargs)
        self.course = course
        self.instance.course = course
        self.instance.tenant = course.tenant
        self.fields['module'].queryset = CourseModule.objects.filter(course=course)


class LearningResourceForm(forms.ModelForm):
    class Meta:
        model = LearningResource
        fields = ['lesson', 'title', 'resource_type', 'description', 'external_url', 'file']
        widgets = {
            'lesson': forms.Select(attrs={'class': 'form-select'}),
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'resource_type': forms.Select(attrs={'class': 'form-select'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'external_url': forms.URLInput(attrs={'class': 'form-control'}),
            'file': forms.ClearableFileInput(attrs={'class': 'form-control'}),
        }

    def __init__(self, *args, course, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.course = course
        self.instance.tenant = course.tenant
        self.fields['lesson'].queryset = CourseLesson.objects.filter(course=course)
        self.fields['file'].required = False
        self.fields['file'].help_text = (
            f'Uploaded to private cloud storage (maximum {settings.LMS_COURSE_FILE_MAX_SIZE_MB} MB).'
        )

    def clean_file(self):
        uploaded_file = self.cleaned_data.get('file')
        if uploaded_file:
            _validate_course_upload(uploaded_file)
        return uploaded_file

    def clean(self):
        cleaned_data = super().clean()
        if not cleaned_data.get('external_url') and not cleaned_data.get('file') and not (
            self.instance.pk and self.instance.file
        ):
            raise ValidationError('Provide an external resource link or upload a course file.')
        return cleaned_data


class CourseAssignmentForm(forms.ModelForm):
    class Meta:
        model = CourseAssignment
        fields = ['title', 'instructions', 'module', 'due_at', 'max_score', 'is_published']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'instructions': forms.Textarea(attrs={'class': 'form-control', 'rows': 6}),
            'module': forms.Select(attrs={'class': 'form-select'}),
            'due_at': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'max_score': forms.NumberInput(attrs={'class': 'form-control', 'min': 0.01, 'step': '0.01'}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, course, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.course = course
        self.instance.tenant = course.tenant
        self.fields['module'].queryset = CourseModule.objects.filter(course=course)
        self.fields['module'].required = False


class AssignmentSubmissionForm(forms.ModelForm):
    class Meta:
        model = AssignmentSubmission
        fields = ['answer_text', 'external_url', 'attachment']
        widgets = {
            'answer_text': forms.Textarea(attrs={'class': 'form-control', 'rows': 8}),
            'external_url': forms.URLInput(attrs={'class': 'form-control'}),
            'attachment': forms.ClearableFileInput(attrs={'class': 'form-control'}),
        }

    def __init__(self, *args, assignment, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.assignment = assignment
        self.instance.course = assignment.course
        self.instance.tenant = assignment.tenant
        self.instance.user = user
        self.fields['attachment'].help_text = (
            f'Uploaded to private cloud storage (maximum {settings.LMS_COURSE_FILE_MAX_SIZE_MB} MB).'
        )

    def clean_attachment(self):
        uploaded_file = self.cleaned_data.get('attachment')
        if uploaded_file:
            _validate_course_upload(uploaded_file)
        return uploaded_file

    def clean(self):
        cleaned_data = super().clean()
        if not (
            (cleaned_data.get('answer_text') or '').strip()
            or cleaned_data.get('external_url')
            or cleaned_data.get('attachment')
            or self.instance.attachment
        ):
            raise ValidationError('Provide written work, upload a file, or add an external link.')
        return cleaned_data


class SubmissionGradeForm(forms.ModelForm):
    class Meta:
        model = AssignmentSubmission
        fields = ['score', 'feedback']
        widgets = {
            'score': forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'step': '0.01'}),
            'feedback': forms.Textarea(attrs={'class': 'form-control', 'rows': 4}),
        }

    def __init__(self, *args, submission, **kwargs):
        super().__init__(*args, instance=submission, **kwargs)
        self.fields['score'].widget.attrs['max'] = str(submission.assignment.max_score)

    def clean_score(self):
        score = self.cleaned_data['score']
        if score > self.instance.assignment.max_score:
            raise ValidationError('The score cannot exceed the assignment maximum.')
        return score


class CoursePostForm(forms.ModelForm):
    class Meta:
        model = CoursePost
        fields = ['title', 'body', 'is_published', 'is_pinned']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'body': forms.Textarea(attrs={'class': 'form-control', 'rows': 5}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'is_pinned': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }


class CoursePostReplyForm(forms.ModelForm):
    class Meta:
        model = CoursePostReply
        fields = ['body']
        widgets = {'body': forms.Textarea(attrs={'class': 'form-control', 'rows': 3})}


class CourseLiveClassForm(forms.ModelForm):
    class Meta:
        model = CourseLiveClass
        fields = [
            'title',
            'description',
            'meeting_mode',
            'provider',
            'join_url',
            'recording_url',
            'starts_at',
            'ends_at',
            'status',
        ]
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'meeting_mode': forms.Select(attrs={'class': 'form-select'}),
            'provider': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Meeting provider'}),
            'join_url': forms.URLInput(attrs={'class': 'form-control'}),
            'recording_url': forms.URLInput(attrs={'class': 'form-control'}),
            'starts_at': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'ends_at': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'status': forms.Select(attrs={'class': 'form-select'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['join_url'].required = False
        self.fields['recording_url'].required = False
        self.fields['provider'].required = False
        self.fields['recording_url'].label = 'Recording/replay link (optional)'
        self.fields['recording_url'].help_text = (
            'Paste an HTTPS link to a replay hosted outside Daarul Portal and accessible to this course\'s learners. '
            'Daarul Portal does not record or host classes. Leave this blank if no recording exists.'
        )
        self.fields['join_url'].help_text = (
            'Required only for an external meeting. Daarul virtual classes use the configured video server.'
        )

    def clean(self):
        cleaned_data = super().clean()
        if (
            cleaned_data.get('meeting_mode') == CourseLiveClass.MODE_EXTERNAL
            and not cleaned_data.get('join_url')
        ):
            self.add_error('join_url', 'Provide a secure meeting link for an external class.')
        if cleaned_data.get('meeting_mode') == CourseLiveClass.MODE_PORTAL:
            cleaned_data['join_url'] = ''
            cleaned_data['provider'] = 'Daarul Virtual Classroom'
        return cleaned_data


COURSE_UPLOAD_EXTENSIONS = {
    '.pdf', '.doc', '.docx', '.ppt', '.pptx', '.xls', '.xlsx', '.txt', '.rtf',
    '.png', '.jpg', '.jpeg', '.gif', '.webp',
    '.mp3', '.m4a', '.ogg', '.wav',
    '.mp4', '.webm', '.mov',
}


def _validate_course_upload(uploaded_file):
    from pathlib import Path

    if not settings.LMS_COURSE_STORAGE_CONFIGURED:
        raise ValidationError(
            'Course file storage is not configured. Ask the platform administrator to configure private object storage.'
        )
    max_bytes = settings.LMS_COURSE_FILE_MAX_SIZE_MB * 1024 * 1024
    if uploaded_file.size > max_bytes:
        raise ValidationError(
            f'Files must be no larger than {settings.LMS_COURSE_FILE_MAX_SIZE_MB} MB.'
        )
    if Path(uploaded_file.name).suffix.lower() not in COURSE_UPLOAD_EXTENSIONS:
        raise ValidationError('This file type is not supported for course uploads.')


class CourseDiscussionMessageForm(forms.ModelForm):
    class Meta:
        model = CourseDiscussionMessage
        fields = ['content', 'attachment']
        widgets = {
            'content': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': 'Write a message to your course...',
            }),
            'attachment': forms.ClearableFileInput(attrs={'class': 'form-control'}),
        }

    def __init__(self, *args, course, thread, sender, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.course = course
        self.instance.tenant = course.tenant
        self.instance.thread = thread
        self.instance.sender = sender
        self.fields['content'].label = 'Message'
        self.fields['attachment'].required = False
        self.fields['attachment'].help_text = (
            f'Optional private attachment (maximum {settings.LMS_COURSE_FILE_MAX_SIZE_MB} MB).'
        )

    def clean_attachment(self):
        uploaded_file = self.cleaned_data.get('attachment')
        if uploaded_file:
            _validate_course_upload(uploaded_file)
        return uploaded_file


class CourseCBTLinkForm(forms.ModelForm):
    class Meta:
        model = CourseCBTLink
        fields = ['course_exam', 'title', 'due_at']
        widgets = {
            'course_exam': forms.Select(attrs={'class': 'form-select'}),
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'due_at': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
        }

    def __init__(self, *args, course, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.course = course
        self.instance.tenant = course.tenant
        if course.owner_scope != CourseOffering.SCOPE_SCHOOL:
            self.fields['course_exam'].queryset = CBTExam.objects.none()
            return
        self.fields['course_exam'].queryset = CBTExam.objects.filter(
            tenant=course.tenant,
            subject=course.class_subject.subject,
            is_active=True,
            is_published=True,
        ).filter(
            Q(school_class__isnull=True)
            | Q(school_class=course.class_subject.school_class)
        ).filter(
            Q(term__isnull=True)
            | Q(term=course.term)
        ).order_by('name')


class CourseQuizForm(forms.ModelForm):
    class Meta:
        model = CourseQuiz
        fields = ['title', 'description', 'opens_at', 'closes_at', 'duration_minutes', 'is_published']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 4}),
            'opens_at': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'closes_at': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'duration_minutes': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, course, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.course = course
        self.instance.tenant = course.tenant


class CourseQuizQuestionForm(forms.Form):
    prompt = forms.CharField(widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 3}))
    options = forms.CharField(
        help_text='Enter one answer option per line (at least two).',
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 5}),
    )
    correct_option = forms.IntegerField(
        min_value=1,
        help_text='Number of the correct option, starting from 1.',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
    )
    marks = forms.DecimalField(
        min_value=0.01,
        initial=1,
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': 0.01, 'step': '0.01'}),
    )

    def clean_options(self):
        options = [option.strip() for option in self.cleaned_data['options'].splitlines() if option.strip()]
        if len(options) < 2:
            raise ValidationError('Enter at least two answer options.')
        return options

    def clean(self):
        cleaned_data = super().clean()
        options = cleaned_data.get('options', [])
        correct_option = cleaned_data.get('correct_option')
        if correct_option is not None and options and correct_option > len(options):
            self.add_error('correct_option', 'Choose an option number from the list.')
        return cleaned_data


class GuardianAccessRequestForm(forms.Form):
    admission_no = forms.CharField(
        max_length=30,
        label='Ward admission number',
        widget=forms.TextInput(attrs={'class': 'form-control'}),
    )

    def __init__(self, *args, user, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.tenant = tenant

    def clean(self):
        cleaned_data = super().clean()
        if not self.user.email:
            raise ValidationError('Add your guardian email to your account before requesting ward access.')
        return cleaned_data

    def clean_admission_no(self):
        admission_no = self.cleaned_data['admission_no'].strip()
        student = Student.objects.filter(
            tenant=self.tenant,
            admission_no=admission_no,
            status='active',
        ).first()
        if student is None or not student.guardian_email or student.guardian_email.casefold() != self.user.email.casefold():
            raise ValidationError('No active student record matches this account email and admission number.')
        self.student = student
        return admission_no


class GuardianVerifyForm(forms.Form):
    code = forms.RegexField(
        regex=r'^\d{6}$',
        max_length=6,
        label='Email verification code',
        widget=forms.TextInput(attrs={'class': 'form-control', 'inputmode': 'numeric', 'autocomplete': 'one-time-code'}),
    )
