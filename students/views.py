from decimal import Decimal

from django.contrib import messages
from django.urls import reverse_lazy
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from django.views.generic import ListView, DetailView, CreateView, UpdateView, DeleteView, TemplateView
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseForbidden
from django.template.loader import render_to_string
from django.db.models import Q, Avg, Count, Sum, Max, Min
from exams.models import Term

try:
    from weasyprint import HTML
    WEASYPRINT_AVAILABLE = True
except ImportError:
    WEASYPRINT_AVAILABLE = False

from .models import Student, StudentApplication, AdmissionFormField, AdmissionFormResponse
from .portal_access import get_portal_student, is_guardian_portal_request
from .forms import (
    StudentForm,
    StudentApplicationForm,
    StudentApplicationReviewForm,
    DynamicAdmissionForm,
)
from school_classes.models import ClassTeacher
from django.http import JsonResponse
from settingsapp.tenant_utils import get_request_tenant, user_is_tenant_admin, user_is_tenant_staff


@login_required
def students_by_class(request):
    """Return students for a given class (AJAX).

    Query params: class_id
    """
    class_id = request.GET.get('class_id')
    if not class_id:
        return JsonResponse({'students': []})
    try:
        students_qs = Student.objects.filter(student_class_id=class_id, status='active').order_by('surname', 'other_names')
        data = [{'id': s.id, 'name': s.get_full_name() if hasattr(s, 'get_full_name') else str(s)} for s in students_qs]
        return JsonResponse({'students': data})
    except Exception:
        return JsonResponse({'students': []})


def user_profile_approved(user):
    """Defensively check if user profile is approved"""
    try:
        return user.profile.is_approved
    except AttributeError:
        return False


def staff_can_edit(user, request=None):
    """Check if user can edit student records for the active tenant."""
    if not user or not user.is_authenticated:
        return False

    try:
        tenant = get_request_tenant(request) if request is not None else None
        if tenant is None:
            return (
                getattr(user, 'profile', None) is not None and
                user.profile.is_approved and
                user.groups.filter(name__in=['Teacher', 'Staff']).exists()
            )
        return getattr(user, 'profile', None) is not None and user.profile.is_approved and user_is_tenant_staff(user, tenant=tenant)
    except AttributeError:
        return False
    except Exception as e:
        import logging
        logger = logging.getLogger(__name__)
        logger.error(f"Error in staff_can_edit: {str(e)}")
        return False


class StudentListView(LoginRequiredMixin, UserPassesTestMixin, ListView):
    model = Student
    template_name = 'students/student_list.html'
    context_object_name = 'students'
    paginate_by = 20

    def test_func(self):
        return user_profile_approved(self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['can_modify'] = staff_can_edit(self.request.user)
        context['is_teacher_user'] = hasattr(self.request.user, 'teacher_profile')
        context['teacher_class_ids'] = []
        if context['is_teacher_user']:
            context['teacher_class_ids'] = list(
                ClassTeacher.objects.filter(
                    teacher=self.request.user.teacher_profile,
                    is_active=True
                ).values_list('school_class_id', flat=True)
            )
        return context


class StudentDetailView(LoginRequiredMixin, UserPassesTestMixin, DetailView):
    model = Student
    template_name = 'students/student_detail.html'
    context_object_name = 'student'

    def test_func(self):
        return user_profile_approved(self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        student = self.get_object()
        is_class_teacher = False
        if hasattr(self.request.user, 'teacher_profile') and student.student_class:
            is_class_teacher = ClassTeacher.objects.filter(
                teacher=self.request.user.teacher_profile,
                school_class=student.student_class,
                is_class_teacher=True,
                is_active=True
            ).exists()

        context['can_modify'] = staff_can_edit(self.request.user)
        context['can_message_teacher'] = self.request.user.is_authenticated and (
            self.request.user.is_superuser or
            user_is_tenant_admin(self.request.user) or
            self.request.user == getattr(student, 'user', None) or
            is_class_teacher
        )
        context['is_class_teacher'] = is_class_teacher
        context['can_view_full_profile'] = (
            self.request.user.is_superuser or
            user_is_tenant_admin(
                self.request.user,
                tenant=get_request_tenant(self.request),
            ) or
            is_class_teacher
        )
        return context


class StudentCreateView(LoginRequiredMixin, UserPassesTestMixin, CreateView):
    model = Student
    form_class = StudentForm
    template_name = 'students/student_form.html'
    success_url = reverse_lazy('students:student_list')

    def test_func(self):
        return staff_can_edit(self.request.user)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['allow_photo_upload'] = (
            self.request.user.is_superuser or user_is_tenant_admin(self.request.user)
        )
        return kwargs

    def form_valid(self, form):
        messages.success(self.request, 'Student created successfully.')
        return super().form_valid(form)


class StudentUpdateView(LoginRequiredMixin, UserPassesTestMixin, UpdateView):
    model = Student
    form_class = StudentForm
    template_name = 'students/student_form.html'
    success_url = reverse_lazy('students:student_list')

    def test_func(self):
        return staff_can_edit(self.request.user)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['allow_photo_upload'] = (
            self.request.user.is_superuser or user_is_tenant_admin(self.request.user)
        )
        return kwargs

    def form_valid(self, form):
        messages.success(self.request, 'Student updated successfully.')
        return super().form_valid(form)


class StudentDeleteView(LoginRequiredMixin, UserPassesTestMixin, DeleteView):
    model = Student
    template_name = 'students/student_confirm_delete.html'
    success_url = reverse_lazy('students:student_list')

    def test_func(self):
        return staff_can_edit(self.request.user)

    def delete(self, request, *args, **kwargs):
        messages.success(self.request, 'Student deleted successfully.')
        return super().delete(request, *args, **kwargs)


@login_required
def student_status_update(request, pk):
    if not (request.user.is_superuser or user_is_tenant_admin(request.user)):
        return redirect('home')
    student = get_object_or_404(Student, pk=pk)
    if request.method == 'POST':
        status = request.POST.get('status')
        date_left = request.POST.get('date_left')
        if status in ['transferred', 'graduated']:
            student.status = status
            if date_left:
                student.date_left = date_left
            student.save()
            messages.success(request, f'Student status updated to {status}.')
            return redirect('students:student_detail', pk=pk)
    return render(request, 'students/student_status_update.html', {'student': student})


class StudentApplicationCreateView(CreateView):
    model = StudentApplication
    form_class = StudentApplicationForm
    template_name = 'students/student_application_modern.html'
    success_url = reverse_lazy('students:student_application')

    def form_valid(self, form):
        if self.request.user.is_authenticated:
            form.instance.submitted_by = self.request.user
        messages.success(self.request, '✓ Your application has been submitted successfully. The school will review it shortly.')
        return super().form_valid(form)


class StudentApplicationListView(LoginRequiredMixin, UserPassesTestMixin, ListView):
    model = StudentApplication
    template_name = 'students/student_application_list.html'
    context_object_name = 'applications'
    paginate_by = 20

    def test_func(self):
        return staff_can_edit(self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['pending_count'] = self.get_queryset().filter(status='pending').count()
        context['accepted_count'] = self.get_queryset().filter(status='accepted').count()
        context['rejected_count'] = self.get_queryset().filter(status='rejected').count()
        return context


class StudentApplicationDetailView(LoginRequiredMixin, UserPassesTestMixin, DetailView):
    model = StudentApplication
    template_name = 'students/student_application_detail.html'
    context_object_name = 'application'

    def test_func(self):
        return staff_can_edit(self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['form_responses'] = AdmissionFormResponse.objects.filter(
            application=self.object
        ).select_related('field')
        return context


@login_required
def print_admission_application(request, pk):
    """Print admission application in PDF format"""
    if not (request.user.is_superuser or user_is_tenant_admin(request.user)):
        return redirect('home')
    
    application = get_object_or_404(StudentApplication, pk=pk)
    form_responses = AdmissionFormResponse.objects.filter(application=application).select_related('field')
    
    context = {
        'application': application,
        'form_responses': form_responses,
    }
    
    html_string = render_to_string('students/admission_application_print.html', context)
    
    # Try to generate PDF, fallback to HTML if weasyprint not available
    try:
        html = HTML(string=html_string, base_url=request.build_absolute_uri('/'))
        pdf = html.write_pdf()
        response = HttpResponse(pdf, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="Application_{application.id}.pdf"'
        return response
    except:
        # Fallback: return HTML for printing
        return HttpResponse(html_string)


class StudentApplicationUpdateView(LoginRequiredMixin, UserPassesTestMixin, UpdateView):
    model = StudentApplication
    form_class = StudentApplicationReviewForm
    template_name = 'students/student_application_form.html'
    success_url = reverse_lazy('students:student_application_list')

    def test_func(self):
        return staff_can_edit(self.request.user)

    def form_valid(self, form):
        form.instance.reviewed_by = self.request.user
        messages.success(self.request, 'Application updated successfully.')
        return super().form_valid(form)


# ==================== STUDENT PORTAL VIEWS ====================

class StudentPortalAccessMixin:
    def dispatch(self, request, *args, **kwargs):
        student = get_portal_student(request)
        if student is None:
            messages.error(request, 'You do not have access to a student portal.')
            return redirect('home')
        if (
            is_guardian_portal_request(request, student)
            and request.resolver_match.url_name == 'student_portal_contact_teacher'
        ):
            raise PermissionDenied('Guardian portal access is read-only.')
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        student = get_portal_student(self.request)
        context['guardian_portal_access'] = is_guardian_portal_request(self.request, student)
        return context


class StudentDashboardView(LoginRequiredMixin, StudentPortalAccessMixin, TemplateView):
    """Student view their own profile and summary"""
    template_name = 'students/portal/student_dashboard.html'
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            student = get_portal_student(self.request)
            if student is None:
                raise Student.DoesNotExist
            context['student'] = student
            context['invoices'] = student.invoices.all().order_by('-issued_date')
            context['pending_invoices'] = student.invoices.filter(status='pending').count()
            context['total_owing'] = student.net_amount_owing
            context['wallet_balance'] = student.wallet_balance
            context['wallet_owed_by_school'] = student.wallet_owed_by_school
            try:
                from cbt.models import CBTExam, CBTStudentAttempt
                now = timezone.now()
                student_class = getattr(student, 'student_class', None)
                student_attempts = (
                    CBTStudentAttempt.objects.filter(student=student.user)
                    if student.user_id
                    else CBTStudentAttempt.objects.none()
                )
                context['active_attempts'] = student_attempts.filter(
                    is_submitted=False
                ).select_related('exam').order_by('-started_at')
                context['recent_cbt_results'] = student_attempts.filter(
                    is_submitted=True
                ).select_related('exam').order_by('-completed_at')[:5]
                if student_class:
                    context['upcoming_cbt_exams'] = CBTExam.objects.filter(
                        exam_mode=CBTExam.REAL,
                        is_active=True,
                        is_published=True,
                        start_datetime__gt=now,
                        school_class=student_class
                    ).order_by('start_datetime')
                else:
                    context['upcoming_cbt_exams'] = CBTExam.objects.none()
            except Exception:
                context['active_attempts'] = []
                context['recent_cbt_results'] = []
                context['upcoming_cbt_exams'] = []
        except Student.DoesNotExist:
            context['student'] = None
        return context
    
class StudentProfileDetailView(LoginRequiredMixin, StudentPortalAccessMixin, DetailView):
    """Student view their full profile"""
    model = Student
    template_name = 'students/portal/student_profile.html'
    context_object_name = 'student'
    
    def get_object(self):
        return get_portal_student(self.request)


class StudentResultsView(LoginRequiredMixin, StudentPortalAccessMixin, TemplateView):
    """Student view their academic results"""
    template_name = 'students/portal/student_results.html'
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            from results.models import StudentResult
            student = get_portal_student(self.request)
            if student is None:
                raise Student.DoesNotExist
            academic_session = self.request.GET.get('academic_session', '').strip()
            term_id = self.request.GET.get('term', '').strip()

            context['student'] = student
            context['selected_academic_session'] = academic_session
            context['selected_term'] = term_id

            # Base query for published results
            results_qs = StudentResult.objects.filter(
                student=student,
                is_published=True
            )

            if academic_session:
                results_qs = results_qs.filter(term__academic_year=academic_session)
            if term_id:
                results_qs = results_qs.filter(term_id=term_id)

            results = results_qs.select_related(
                'class_subject__subject',
                'term',
                'result_template'
            ).order_by('-term__academic_year', '-term__name')

            context['results'] = results
            context['academic_sessions'] = StudentResult.objects.filter(
                student=student,
                is_published=True
            ).order_by('term__academic_year').values_list('term__academic_year', flat=True).distinct()
            term_qs = Term.objects.filter(
                studentresult__student=student,
                studentresult__is_published=True
            ).distinct().order_by('academic_year', 'name')
            if academic_session:
                term_qs = term_qs.filter(academic_year=academic_session)

            context['terms'] = term_qs

            # Performance summary for the filtered results
            published_results = results.filter(percentage__isnull=False)
            average_percentage = published_results.aggregate(avg=Avg('percentage'))['avg'] or 0
            result_count = published_results.count()

            performance_by_term = published_results.values(
                'term__id',
                'term__display_name',
                'term__academic_year'
            ).annotate(
                avg_percentage=Avg('percentage'),
                total_score=Sum('total_score')
            ).order_by('term__academic_year', 'term__name')

            top_subjects = published_results.values(
                'class_subject__subject__name'
            ).annotate(
                avg_percentage=Avg('percentage')
            ).order_by('-avg_percentage')[:5]

            context['performance_summary'] = {
                'result_count': result_count,
                'average_percentage': round(float(average_percentage), 2) if average_percentage else 0,
                'highest_percentage': published_results.aggregate(max_percent=Max('percentage'))['max_percent'] or 0,
                'lowest_percentage': published_results.aggregate(min_percent=Min('percentage'))['min_percent'] or 0,
            }
            context['performance_by_term'] = list(performance_by_term)
            context['top_subjects'] = list(top_subjects)
            context['chart_labels'] = [
                f"{item['term__display_name']} {item['term__academic_year']}"
                for item in performance_by_term
            ]
            context['chart_data'] = [
                round(float(item['avg_percentage'] or 0), 2)
                for item in performance_by_term
            ]

        except Student.DoesNotExist:
            context['student'] = None
            context['results'] = []
            context['academic_sessions'] = []
            context['terms'] = []
            context['selected_academic_session'] = ''
            context['selected_term'] = ''
            context['performance_summary'] = {}
            context['performance_by_term'] = []
            context['top_subjects'] = []
            context['chart_labels'] = []
            context['chart_data'] = []
        except Exception as e:
            import logging
            logger = logging.getLogger(__name__)
            logger.error(f"Error in StudentResultsView: {str(e)}")
            context['student'] = None
            context['results'] = []
            context['academic_sessions'] = []
            context['terms'] = []
            context['selected_academic_session'] = ''
            context['selected_term'] = ''
            context['performance_summary'] = {}
            context['performance_by_term'] = []
            context['top_subjects'] = []
            context['chart_labels'] = []
            context['chart_data'] = []
        return context


class StudentFeesView(LoginRequiredMixin, StudentPortalAccessMixin, TemplateView):
    """Student view their fee/invoice records"""
    template_name = 'students/portal/student_fees.html'
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            from payroll.models import StudentPayment
            student = get_portal_student(self.request)
            if student is None:
                raise Student.DoesNotExist
            academic_session = self.request.GET.get('academic_session', '').strip()
            term_id = self.request.GET.get('term', '').strip()

            invoices = student.invoices.all().order_by('-issued_date')
            if academic_session:
                invoices = invoices.filter(academic_session=academic_session)
            if term_id:
                invoices = invoices.filter(term_id=term_id)

            payments = StudentPayment.objects.filter(invoice__in=invoices).order_by('-payment_date')

            context['student'] = student
            context['invoices'] = invoices
            context['payments'] = payments
            context['wallet_balance'] = student.wallet_balance
            context['wallet_owed_by_school'] = student.wallet_owed_by_school
            context['academic_sessions'] = student.invoices.order_by('academic_session').values_list('academic_session', flat=True).distinct()
            context['terms'] = Term.objects.filter(invoices__student=student).distinct().order_by('academic_year', 'name')
            context['selected_academic_session'] = academic_session
            context['selected_term'] = term_id

            # Summary calculations: only amounts actually applied to the student's
            # invoices should count as paid. Raw payment records can include wallet
            # credit/remaining balances that are not actual school collections.
            total_due = sum(Decimal(str(inv.amount_due or 0)) for inv in invoices)
            total_paid = sum(Decimal(str(inv.total_paid or 0)) for inv in invoices)
            total_owing = sum(
                max(Decimal('0.00'), Decimal(str(inv.balance or 0)))
                for inv in invoices
            )
            context['total_due'] = total_due
            context['total_paid'] = total_paid
            context['total_owing'] = total_owing
        except Student.DoesNotExist:
            context['student'] = None
        except Exception as e:
            import logging
            logger = logging.getLogger(__name__)
            logger.error(f"Error in StudentFeesView: {str(e)}")
            context['student'] = None
            context['invoices'] = []
            context['payments'] = []
            context['academic_sessions'] = []
            context['terms'] = []
            context['selected_academic_session'] = ''
            context['selected_term'] = ''
            context['total_due'] = 0
            context['total_paid'] = 0
            context['total_owing'] = 0
        return context


class StudentDownloadReportCardView(LoginRequiredMixin, StudentPortalAccessMixin, TemplateView):
    """Student download their report card as PDF"""
    template_name = 'students/portal/download_report_card.html'
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            from results.models import TermResult
            student = get_portal_student(self.request)
            if student is None:
                raise Student.DoesNotExist
            academic_session = self.request.GET.get('academic_session', '').strip()
            term_id = self.request.GET.get('term', '').strip()

            all_term_results = TermResult.objects.filter(student=student)
            term_results = all_term_results
            if academic_session:
                term_results = term_results.filter(term__academic_year=academic_session)
            if term_id:
                term_results = term_results.filter(term_id=term_id)

            from results.models import StudentResult
            context['student'] = student
            filtered_term_results = term_results.select_related('term', 'result_template').order_by('-term__academic_year', '-term__name')
            context['term_results'] = filtered_term_results
            context['results_by_term'] = {
                tr.id: StudentResult.objects.filter(
                    student=student,
                    term=tr.term,
                    result_template=tr.result_template
                ).select_related('class_subject__subject').order_by('class_subject__order')
                for tr in filtered_term_results
            }
            context['academic_sessions'] = all_term_results.order_by('term__academic_year').values_list('term__academic_year', flat=True).distinct()
            context['terms'] = Term.objects.filter(term_results__student=student).distinct().order_by('academic_year', 'name')
            selected_term_obj = Term.objects.filter(pk=term_id).first() if term_id else None
            context['selected_academic_session'] = academic_session
            context['selected_term'] = term_id
            context['selected_term_obj'] = selected_term_obj

            # Add invoices/payments for the selected session or term to support report card download views.
            from payroll.models import StudentInvoice, StudentPayment
            invoice_query = StudentInvoice.objects.filter(student=student)
            if academic_session:
                invoice_query = invoice_query.filter(academic_session=academic_session)
            if term_id:
                invoice_query = invoice_query.filter(term_id=term_id)
            context['invoices'] = invoice_query.order_by('-issued_date')
            context['payments'] = StudentPayment.objects.filter(invoice__in=context['invoices']).order_by('-payment_date')
        except Student.DoesNotExist:
            context['student'] = None
            context['term_results'] = []
            context['academic_sessions'] = []
            context['terms'] = []
            context['selected_academic_session'] = ''
            context['selected_term'] = ''
        except Exception as e:
            import logging
            logger = logging.getLogger(__name__)
            logger.error(f"Error in StudentDownloadReportCardView: {str(e)}")
            context['student'] = None
            context['term_results'] = []
            context['academic_sessions'] = []
            context['terms'] = []
            context['selected_academic_session'] = ''
            context['selected_term'] = ''
        return context
    
    def get(self, request, *args, **kwargs):
        try:
            context = self.get_context_data(**kwargs)
            student = context.get('student')

            # If PDF download is requested
            if request.GET.get('format') == 'pdf' and WEASYPRINT_AVAILABLE:
                from results.models import TermResult, StudentResult
                term_id = request.GET.get('term_id', '').strip()
                if not term_id:
                    messages.error(request, 'Please select a term before downloading a report card.')
                    return redirect('students:student_portal_report_card')

                selected_term = get_object_or_404(Term, pk=term_id)
                selected_term_result = TermResult.objects.filter(
                    student=student,
                    term=selected_term
                ).select_related('result_template').first()

                if selected_term_result:
                    selected_results = StudentResult.objects.filter(
                        student=student,
                        term=selected_term,
                        result_template=selected_term_result.result_template
                    ).select_related('class_subject__subject').order_by('class_subject__order')
                else:
                    selected_results = StudentResult.objects.filter(
                        student=student,
                        term=selected_term
                    ).select_related('class_subject__subject').order_by('class_subject__order')

                context['selected_term'] = term_id
                context['selected_term_obj'] = selected_term
                context['selected_term_result'] = selected_term_result
                context['selected_results'] = selected_results

                from results.models import StudentConduct
                from attendance.models import AttendanceRecord, AttendanceSession
                context['student_conduct'] = StudentConduct.objects.filter(student=student, term=selected_term).first()
                attendance_class = (
                    selected_term_result.result_template.school_class
                    if selected_term_result else
                    selected_results.first().class_subject.school_class
                    if selected_results.exists() else
                    student.student_class
                )
                attendance_records = AttendanceRecord.objects.filter(
                    student=student,
                    school_class=attendance_class,
                    date__gte=selected_term.start_date,
                    date__lte=selected_term.end_date
                ) if selected_term.start_date and selected_term.end_date else AttendanceRecord.objects.none()
                attendance_sessions = attendance_records.values('date').distinct().count()
                attended_sessions = sum(record.present_sessions for record in attendance_records)
                total_sessions = attendance_sessions * 2
                attendance_days_opened = AttendanceSession.objects.filter(
                    school_class=attendance_class,
                    date__gte=selected_term.start_date,
                    date__lte=selected_term.end_date,
                    day_type='school_day',
                ).values('date').distinct().count() if selected_term.start_date and selected_term.end_date else 0
                if attendance_days_opened == 0:
                    attendance_days_opened = attendance_sessions
                attendance_days_present = attendance_records.filter(present=True).values('date').distinct().count()
                attendance_days_absent = max(attendance_days_opened - attendance_days_present, 0)
                attendance_percentage = round(
                    attendance_days_present / attendance_days_opened * 100, 2
                ) if attendance_days_opened > 0 else None

                if (attendance_percentage is None or attendance_sessions == 0) and context['student_conduct']:
                    if getattr(context['student_conduct'], 'manual_attendance_percentage', None) is not None:
                        attendance_percentage = float(context['student_conduct'].manual_attendance_percentage)
                        attended_sessions = context['student_conduct'].manual_attendance_sessions_attended or attended_sessions
                        total_sessions = context['student_conduct'].manual_attendance_total_sessions or total_sessions
                        attendance_sessions = context['student_conduct'].manual_attendance_days_marked or attendance_sessions
                        attendance_days_opened = context['student_conduct'].manual_attendance_days_marked or attendance_days_opened
                        attendance_days_present = (attended_sessions + 1) // 2
                        attendance_days_absent = max(attendance_days_opened - attendance_days_present, 0)

                context['attendance_sessions'] = attendance_sessions
                context['attendance_days_opened'] = attendance_days_opened
                context['attendance_days_present'] = attendance_days_present
                context['attendance_days_absent'] = attendance_days_absent
                context['report_card_class'] = attendance_class
                context['attended_sessions'] = attended_sessions
                context['attendance_total_sessions'] = total_sessions
                context['attendance_percentage'] = attendance_percentage
                context['attendance_percentage_str'] = None if attendance_percentage is None else str(attendance_percentage)
                context['has_attendance'] = (
                    attendance_days_opened > 0 or attendance_sessions > 0 or
                    (context['student_conduct'] is not None and getattr(context['student_conduct'], 'manual_attendance_percentage', None) is not None) or
                    (attendance_percentage is not None)
                )

                html_string = render_to_string('students/portal/report_card_pdf.html', context)
                html = HTML(string=html_string, base_url=request.build_absolute_uri('/'))
                pdf = html.write_pdf()
                response = HttpResponse(pdf, content_type='application/pdf')
                response['Content-Disposition'] = f'attachment; filename="report_card_{student.admission_no}_{selected_term.name}.pdf"'
                return response
        except Student.DoesNotExist:
            messages.error(request, 'Student profile not found.')
            return redirect('students:student_portal_dashboard')

        return super().get(request, *args, **kwargs)


class StudentClassTimetableView(LoginRequiredMixin, StudentPortalAccessMixin, TemplateView):
    """Student view their class timetable"""
    template_name = 'students/portal/class_timetable.html'
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            student = get_portal_student(self.request)
            if student is None:
                raise Student.DoesNotExist
            context['student'] = student
            context['class'] = student.student_class
            
            # Get class subjects for the student's current class
            if student.student_class:
                from exams.models import ClassSubject
                context['class_subjects'] = ClassSubject.objects.filter(
                    school_class=student.student_class
                ).select_related('subject').order_by('order')
            else:
                context['class_subjects'] = []
        except Student.DoesNotExist:
            context['student'] = None
            context['class'] = None
            context['class_subjects'] = []
        return context


class StudentClassAnnouncementsView(LoginRequiredMixin, StudentPortalAccessMixin, TemplateView):
    """Student view class announcements"""
    template_name = 'students/portal/class_announcements.html'
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            from announcements.models import Announcement
            student = get_portal_student(self.request)
            if student is None:
                raise Student.DoesNotExist
            context['student'] = student
            
            # Get announcements for the student's class
            if student.student_class:
                context['announcements'] = Announcement.objects.filter(
                    school_class=student.student_class,
                    is_published=True
                ).select_related('created_by').order_by('-created_at')
            else:
                context['announcements'] = []
        except Student.DoesNotExist:
            context['student'] = None
            context['announcements'] = []
        return context


class StudentAttendanceView(LoginRequiredMixin, StudentPortalAccessMixin, TemplateView):
    """Student view their own attendance records"""
    template_name = 'students/portal/student_attendance.html'
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            from attendance.models import AttendanceRecord
            student = get_portal_student(self.request)
            if student is None:
                raise Student.DoesNotExist
            context['student'] = student
            
            # Get attendance records for this student
            context['attendance_records'] = AttendanceRecord.objects.filter(
                student=student
            ).select_related('school_class').order_by('-date')
            
            # Calculate attendance summary
            total_records = context['attendance_records'].count()
            present_count = context['attendance_records'].filter(present=True).count()
            absent_count = context['attendance_records'].filter(present=False).count()
            
            context['total_sessions'] = total_records
            context['present_count'] = present_count
            context['absent_count'] = absent_count
            context['attendance_percentage'] = (present_count / total_records * 100) if total_records > 0 else 0
        except Student.DoesNotExist:
            context['student'] = None
            context['attendance_records'] = []
        except Exception as e:
            import logging
            logger = logging.getLogger(__name__)
            logger.error(f"Error in StudentAttendanceView: {str(e)}")
            context['student'] = None
            context['attendance_records'] = []
        return context


class StudentContactTeacherView(LoginRequiredMixin, StudentPortalAccessMixin, TemplateView):
    """Student contact teachers through portal messages"""
    template_name = 'students/portal/contact_teacher.html'
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            from school_classes.models import ClassTeacher
            student = get_portal_student(self.request)
            if student is None:
                raise Student.DoesNotExist
            context['student'] = student
            
            # Get teachers for the student's class
            if student.student_class:
                context['teachers'] = ClassTeacher.objects.filter(
                    school_class=student.student_class,
                    is_active=True
                ).select_related('teacher__user', 'subject').order_by('teacher__user__first_name')
            else:
                context['teachers'] = []
        except Student.DoesNotExist:
            context['student'] = None
            context['teachers'] = []
        except Exception as e:
            import logging
            logger = logging.getLogger(__name__)
            logger.error(f"Error in StudentContactTeacherView: {str(e)}")
            context['student'] = None
            context['teachers'] = []
        return context


# ==================== ADMIN: STUDENT PERMISSIONS ====================

def user_is_admin(user):
    """Check if user is admin/staff"""
    try:
        return user.is_superuser or user_is_tenant_admin(user)
    except:
        return False


@login_required
def grant_student_permission(request, student_id, permission_code):
    """Admin grants a permission to a student"""
    from .models import StudentPermission
    
    if not user_is_admin(request.user):
        return HttpResponseForbidden('You do not have permission.')
    
    student = get_object_or_404(Student, pk=student_id)
    perm, _ = StudentPermission.objects.get_or_create(
        student=student,
        permission=permission_code
    )
    perm.is_granted = True
    perm.granted_by = request.user
    perm.save()

    perm_display = dict(StudentPermission.PERMISSION_CHOICES).get(permission_code)
    messages.success(
        request,
        f'Permission "{perm_display}" granted to {student.full_name()}.'
    )
    return redirect('students:student_permissions_detail', student_id=student_id)


@login_required
def revoke_student_permission(request, student_id, permission_code):
    """Admin revokes a permission from a student"""
    from .models import StudentPermission
    
    if not user_is_admin(request.user):
        return HttpResponseForbidden('You do not have permission.')

    student = get_object_or_404(Student, pk=student_id)
    perm, _ = StudentPermission.objects.get_or_create(
        student=student,
        permission=permission_code
    )
    perm.is_granted = False
    perm.save()

    perm_display = dict(StudentPermission.PERMISSION_CHOICES).get(permission_code)
    messages.success(
        request,
        f'Permission "{perm_display}" revoked from {student.full_name()}.'
    )
    return redirect('students:student_permissions_detail', student_id=student_id)


class StudentPermissionsView(LoginRequiredMixin, UserPassesTestMixin, ListView):
    template_name = 'students/admin/permissions_list.html'
    context_object_name = 'permissions'
    paginate_by = 50

    def test_func(self):
        return user_is_admin(self.request.user)

    def get_queryset(self):
        from .models import StudentPermission
        student_id = self.kwargs.get('student_id')
        if student_id:
            return StudentPermission.objects.filter(
                student_id=student_id
            ).select_related('student__user', 'granted_by')
        return StudentPermission.objects.select_related(
            'student__user', 'granted_by'
        ).order_by('-granted_at')

    def get_context_data(self, **kwargs):
        from .models import StudentPermission
        context = super().get_context_data(**kwargs)
        
        student_id = self.kwargs.get('student_id')
        if student_id:
            try:
                student = Student.objects.get(pk=student_id)
                context['student'] = student
                context['all_permissions'] = StudentPermission.PERMISSION_CHOICES
            except Student.DoesNotExist:
                pass
        
        context['students'] = Student.objects.filter(
            user__is_active=True
        ).select_related('user', 'student_class').order_by('surname', 'other_names')
        
        return context


class BulkStudentPermissionView(LoginRequiredMixin, UserPassesTestMixin, TemplateView):
    """Admin bulk assign/revoke permissions for students"""
    template_name = 'students/admin/bulk_permissions.html'

    def test_func(self):
        return user_is_admin(self.request.user)

    def get_context_data(self, **kwargs):
        from .models import StudentPermission
        context = super().get_context_data(**kwargs)
        context['students'] = Student.objects.filter(
            user__is_active=True
        ).select_related('user').order_by('surname', 'other_names')
        context['permission_choices'] = StudentPermission.PERMISSION_CHOICES
        
        # If a student is selected, show their current permissions
        student_id = self.request.GET.get('student_id')
        if student_id:
            try:
                student = Student.objects.get(pk=student_id)
                context['selected_student'] = student
                
                # Get all permissions with their current granted status for this student
                from .models import StudentPermission
                granted_perms = StudentPermission.objects.filter(
                    student=student,
                    is_granted=True
                ).values_list('permission', flat=True)
                context['granted_permissions'] = list(granted_perms)
            except Student.DoesNotExist:
                pass
        
        return context

    def post(self, request, *args, **kwargs):
        from .models import StudentPermission
        from django.http import HttpResponseForbidden
        
        student_id = request.POST.get('student_id')
        if not student_id:
            messages.error(request, 'Please select a student.')
            return redirect('bulk_student_permissions')
        
        student = get_object_or_404(Student, pk=student_id)
        
        # Get all selected permissions from the form
        selected_permissions = request.POST.getlist('permissions')
        
        # Grant/Revoke all permissions based on checkbox state
        for code, name in StudentPermission.PERMISSION_CHOICES:
            perm_obj, _ = StudentPermission.objects.get_or_create(
                student=student,
                permission=code
            )
            is_granted = code in selected_permissions
            perm_obj.is_granted = is_granted
            perm_obj.granted_by = request.user
            perm_obj.save()

        messages.success(
            request,
            f'Permissions updated for {student.full_name()}.'
        )
        return redirect('students:student_permissions_detail', student_id=student_id)
