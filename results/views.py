import math
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from django.shortcuts import render, get_object_or_404, redirect
from django.urls import reverse
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.http import HttpResponse
from django.template.loader import get_template
from django.db.models import Avg, Count, Sum, Q, Max, Min
from django.db.models.functions import Lower
from django.views.generic import TemplateView, ListView
from django.utils.decorators import method_decorator
from students.models import Student
from exams.models import Term, ClassSubject
from school_classes.models import SchoolClasses, ClassTeacher, Teacher
from attendance.models import AttendanceRecord, AttendanceSession
from .models import (
    StudentResult, TermResult, ResultTemplate,
    GradeScale, Promotion, ReportCardComment, StudentConduct,
    WeeklyAssessmentRecord
)
from settingsapp.tenant_utils import get_request_tenant, user_is_tenant_admin, user_is_tenant_staff


def user_profile_approved(user):
    """Defensively check if user profile is approved"""
    try:
        return user.profile.is_approved
    except AttributeError:
        return False


def user_is_staff(user):
    """Check if user is staff/teacher on the current tenant."""
    try:
        tenant = get_request_tenant(getattr(user, '_tenant_request', None)) if hasattr(user, '_tenant_request') else getattr(user, 'tenant', None)
        if tenant is None:
            tenant = get_request_tenant(getattr(user, '_tenant_request', None))
        return user.profile.is_approved and user_is_tenant_staff(user, tenant=tenant)
    except AttributeError:
        return False


def _report_card_access_denied(request, message):
    student_profile = getattr(request.user, 'student_profile', None)
    return_url = reverse('student_results_lookup') if student_profile else reverse('home')
    return render(request, 'errors/403.html', {
        'message': message,
        'return_url': return_url,
        'return_label': 'Return to results' if student_profile else 'Return home',
    }, status=403)


def get_next_school_class(source_class):
    """Find the next class in ordering for bulk promotion."""
    ordered_classes = list(SchoolClasses.objects.order_by('level', 'class_name'))
    for index, cls in enumerate(ordered_classes):
        if cls.pk == source_class.pk:
            return ordered_classes[index + 1] if index + 1 < len(ordered_classes) else None
    return None


def generate_distinct_chart_colors(label_count):
    """Create a palette of distinct colors for each chart label."""
    label_count = max(int(label_count or 0), 1)
    colors = []
    for index in range(label_count):
        hue = (index * 360 / label_count) % 360
        colors.append(f"hsl({hue}, 70%, 45%)")
    return colors


def build_weekly_assessment_chart_data(
    queryset,
    academic_year='',
    term_id='',
    subject_id='',
    week_from='',
    week_to='',
    week_number='',
):
    """Build chart labels/data that respond to the active weekly assessment filter context.

    When a subject filter is selected, the chart compares the selected subject across weeks.
    When a week filter is selected without a subject, it compares subjects for that week range.
    Otherwise, the chart falls back to the default subject comparison view.
    """
    if subject_id:
        grouped = list(
            queryset.filter(class_subject__subject_id=subject_id)
            .values('week_number')
            .annotate(avg_percentage=Avg('percentage'))
            .order_by('week_number')
        )
        labels = [f"Week {item['week_number']}" for item in grouped]
        data = [round(float(item['avg_percentage'] or 0), 2) for item in grouped]
        return labels, data

    if week_from or week_to or week_number:
        if week_number:
            grouped = list(
                queryset.filter(week_number=int(week_number))
                .values('class_subject__subject__name')
                .annotate(avg_percentage=Avg('percentage'))
                .order_by('-avg_percentage')
            )
        else:
            grouped = list(
                queryset.values('class_subject__subject__name')
                .annotate(avg_percentage=Avg('percentage'))
                .order_by('-avg_percentage')
            )

        labels = [item['class_subject__subject__name'] for item in grouped]
        data = [round(float(item['avg_percentage'] or 0), 2) for item in grouped]
        return labels, data

    grouped = list(
        queryset.values('class_subject__subject__name')
        .annotate(avg_percentage=Avg('percentage'))
        .order_by('-avg_percentage')
    )
    labels = [item['class_subject__subject__name'] for item in grouped]
    data = [round(float(item['avg_percentage'] or 0), 2) for item in grouped]
    return labels, data


@login_required
def results_home(request):
    """Main results dashboard"""
    if not user_profile_approved(request.user):
        messages.error(request, 'Your account is not approved yet.')
        return redirect('home')

    # Get active terms
    active_terms = Term.objects.filter(is_active=True)

    # Get classes with results
    classes_with_results = SchoolClasses.objects.filter(
        students__results__isnull=False
    ).distinct()

    context = {
        'active_terms': active_terms,
        'classes_with_results': classes_with_results,
        'can_manage_broadsheets': request.user.is_superuser or user_is_tenant_admin(request.user),
    }

    return render(request, 'results/results_home.html', context)


@login_required
def select_class_for_report_card(request):
    """Select class and term to view report cards"""
    if not user_profile_approved(request.user):
        messages.error(request, 'Your account is not approved yet.')
        return redirect('home')

    if request.method == 'POST':
        class_id = request.POST.get('school_class')
        term_id = request.POST.get('term')
        
        if class_id and term_id:
            return redirect('report_card_student_list', class_id=class_id, term_id=term_id)
        else:
            messages.error(request, 'Please select both class and term.')

    # Get available classes
    if request.user.is_superuser or user_is_tenant_admin(request.user):
        # Admins see all classes
        classes = SchoolClasses.objects.all().order_by('class_name')
    elif user_is_staff(request.user):
        # Teachers see only assigned classes
        try:
            teacher_instance = request.user.teacher_profile
            classes = SchoolClasses.objects.filter(
                teachers__teacher=teacher_instance
            ).distinct().order_by('class_name')
        except Teacher.DoesNotExist:
            classes = SchoolClasses.objects.none()
    else:
        # Non-staff users can access their own class if they're a student
        if hasattr(request.user, 'student'):
            classes = SchoolClasses.objects.filter(id=request.user.student.student_class_id)
        else:
            classes = SchoolClasses.objects.none()

    # Get active terms
    terms = Term.objects.filter(is_active=True).order_by('academic_year')

    context = {
        'classes': classes,
        'terms': terms,
    }

    return render(request, 'results/select_class_for_report_card.html', context)


@login_required
def report_card_student_list(request, class_id, term_id):
    """List students in a class for viewing their report cards"""
    if not user_profile_approved(request.user):
        messages.error(request, 'Your account is not approved yet.')
        return redirect('home')

    school_class = get_object_or_404(SchoolClasses, pk=class_id)
    term = get_object_or_404(Term, pk=term_id)

    # Check permission - teachers can only view their assigned classes, admins can view all
    if request.user.is_superuser or user_is_tenant_admin(request.user):
        # Admins have access to all classes
        pass
    elif user_is_staff(request.user):
        try:
            teacher_instance = request.user.teacher_profile
            has_permission = ClassTeacher.objects.filter(
                teacher=teacher_instance, 
                school_class=school_class
            ).exists()
            if not has_permission:
                messages.error(request, 'You do not have permission to view this class.')
                return redirect('select_class_for_report_card')
        except Teacher.DoesNotExist:
            messages.error(request, 'You do not have permission to view this class.')
            return redirect('select_class_for_report_card')
    else:
        # Students can view their own class
        if not (hasattr(request.user, 'student') and request.user.student.student_class == school_class):
            messages.error(request, 'You do not have permission to view this class.')
            return redirect('select_class_for_report_card')

    # Optional academic session, term, and student filters from GET
    academic_session = request.GET.get('academic_session', '').strip()
    selected_term_id = request.GET.get('term', '').strip()
    selected_student_id = request.GET.get('student', '').strip()
    selected_term = None
    selected_student = None
    if selected_term_id:
        try:
            selected_term = Term.objects.get(pk=selected_term_id)
        except Term.DoesNotExist:
            selected_term_id = ''
    if selected_student_id:
        try:
            selected_student = Student.objects.get(pk=selected_student_id)
        except Student.DoesNotExist:
            selected_student_id = ''

    if selected_term and academic_session and selected_term.academic_year != academic_session:
        selected_term = None
        selected_term_id = ''

    display_term = selected_term or term
    if academic_session and not selected_term:
        display_term = Term.objects.filter(
            academic_year=academic_session,
            name=term.name,
        ).first()

    # Check if result template exists for the current display term
    try:
        result_template = ResultTemplate.objects.get(
            school_class=school_class,
            term=display_term,
            is_active=True
        )
    except ResultTemplate.DoesNotExist:
        messages.warning(request, 'No result template found for this class and term.')
        result_template = None

    # Build the student list from the selected filters
    student_results_qs = StudentResult.objects.filter(
        class_subject__school_class=school_class,
        result_template__school_class=school_class,
    )
    if display_term:
        student_results_qs = student_results_qs.filter(term=display_term)
    else:
        student_results_qs = student_results_qs.none()
    if selected_student:
        student_results_qs = student_results_qs.filter(student=selected_student)

    student_ids = set(student_results_qs.values_list('student_id', flat=True).distinct())
    if display_term:
        student_ids.update(TermResult.objects.filter(
            term=display_term,
            result_template__school_class=school_class,
        ).values_list('student_id', flat=True))
    students_base = Student.objects.filter(
        Q(student_class=school_class, status='active') |
        Q(results__class_subject__school_class=school_class) |
        Q(term_results__result_template__school_class=school_class)
    ).distinct()

    has_historical_filter = bool(academic_session or selected_term_id)
    if selected_student and selected_student.id not in student_ids:
        selected_student = None
        selected_student_id = ''

    if selected_student:
        students = students_base.filter(pk=selected_student.id).order_by('surname', 'other_names')
    elif has_historical_filter:
        students = Student.objects.filter(pk__in=student_ids).order_by('surname', 'other_names')
    elif student_ids:
        students = students_base.filter(pk__in=student_ids).order_by('surname', 'other_names')
    elif selected_student_id or not display_term:
        students = Student.objects.none()
    else:
        students = students_base.filter(
            Q(student_class=school_class, status='active') |
            Q(results__class_subject__school_class=school_class, results__term=display_term) |
            Q(term_results__term=display_term, term_results__result_template__school_class=school_class)
        ).distinct().order_by('surname', 'other_names')

    # Build performance aggregates for the class based on the active filters
    performance_summary = {}
    performance_by_term = []
    top_subjects = []
    chart_labels = []
    chart_data = []
    chart_title = 'Student Performance Across Sessions'
    chart_series_label = 'Average Percentage'
    chart_x_label = 'Student'
    chart_type = request.GET.get('chart_type', 'bar').strip().lower() or 'bar'

    chart_results = StudentResult.objects.filter(
        class_subject__school_class=school_class,
        result_template__school_class=school_class,
        percentage__isnull=False,
    )
    if display_term:
        chart_results = chart_results.filter(term=display_term)
    else:
        chart_results = chart_results.none()
    if selected_student:
        chart_results = chart_results.filter(student=selected_student)

    published_results = chart_results
    avg_pct = published_results.aggregate(avg=Avg('percentage'))['avg'] or 0
    result_count = published_results.count()

    performance_summary = {
        'result_count': result_count,
        'average_percentage': round(float(avg_pct), 2) if avg_pct else 0,
        'highest_percentage': published_results.aggregate(max_percent=Max('percentage'))['max_percent'] or 0,
        'lowest_percentage': published_results.aggregate(min_percent=Min('percentage'))['min_percent'] or 0,
    }

    if selected_term:
        top_subjects = published_results.values('class_subject__subject__name').annotate(
            avg_percentage=Avg('percentage')
        ).order_by('-avg_percentage')[:10]
        chart_labels = [item['class_subject__subject__name'] for item in top_subjects]
        chart_data = [round(float(item['avg_percentage'] or 0), 2) for item in top_subjects]
        performance_by_term = []
        chart_title = f'Subject Performance for {selected_term.display_name} ({selected_term.academic_year})'
        chart_series_label = 'Average Percentage'
        chart_x_label = 'Subject'
    elif selected_student:
        performance_by_term = published_results.values(
            'term__id', 'term__display_name', 'term__academic_year'
        ).annotate(avg_percentage=Avg('percentage')).order_by('term__academic_year', 'term__name')
        chart_labels = [f"{item['term__display_name']} ({item['term__academic_year']})" for item in performance_by_term]
        chart_data = [round(float(item['avg_percentage'] or 0), 2) for item in performance_by_term]
        top_subjects = published_results.values('class_subject__subject__name').annotate(
            avg_percentage=Avg('percentage')
        ).order_by('-avg_percentage')[:5]
        chart_title = f'Performance for {selected_student.full_name()} across terms'
        chart_series_label = 'Average Percentage'
        chart_x_label = 'Term'
    elif academic_session:
        performance_by_term = published_results.values(
            'term__id', 'term__display_name', 'term__academic_year'
        ).annotate(avg_percentage=Avg('percentage')).order_by('term__academic_year', 'term__name')
        chart_labels = [f"{item['term__display_name']} ({item['term__academic_year']})" for item in performance_by_term]
        chart_data = [round(float(item['avg_percentage'] or 0), 2) for item in performance_by_term]
        top_subjects = published_results.values('class_subject__subject__name').annotate(
            avg_percentage=Avg('percentage')
        ).order_by('-avg_percentage')[:5]
        chart_title = f'Performance Across Terms for {academic_session}'
        chart_series_label = 'Average Percentage'
        chart_x_label = 'Term'
    else:
        performance_by_term = published_results.values(
            'student__id', 'student__surname', 'student__other_names'
        ).annotate(avg_percentage=Avg('percentage')).order_by('student__surname', 'student__other_names')
        chart_labels = [
            ' '.join(filter(None, [item['student__surname'], item['student__other_names']])).strip() or f'Student {idx + 1}'
            for idx, item in enumerate(performance_by_term)
        ]
        chart_data = [round(float(item['avg_percentage'] or 0), 2) for item in performance_by_term]
        top_subjects = published_results.values('class_subject__subject__name').annotate(
            avg_percentage=Avg('percentage')
        ).order_by('-avg_percentage')[:5]

    chart_colors = generate_distinct_chart_colors(len(chart_labels))

    context = {
        'school_class': school_class,
        'term': display_term,
        'students': students,
        'result_template': result_template,
        'academic_sessions': Term.objects.order_by('academic_year').values_list('academic_year', flat=True).distinct(),
        'selected_academic_session': academic_session,
        'students_for_filter': (
            Student.objects.filter(pk__in=student_ids).order_by('surname', 'other_names')
            if has_historical_filter else students_base.order_by('surname', 'other_names')
        ),
        'selected_student': selected_student,
        'selected_student_id': selected_student_id,
        'terms': Term.objects.filter(academic_year=academic_session).order_by('name') if academic_session else Term.objects.order_by('academic_year', 'name'),
        'selected_term': selected_term_id,
        'performance_summary': performance_summary,
        'performance_by_term': list(performance_by_term),
        'top_subjects': list(top_subjects),
        'chart_labels': chart_labels,
        'chart_data': chart_data,
        'chart_title': chart_title,
        'chart_series_label': chart_series_label,
        'chart_x_label': chart_x_label,
        'chart_type': chart_type,
        'chart_colors': chart_colors,
    }

    return render(request, 'results/report_card_student_list.html', context)


@login_required
def class_results(request, class_id, term_id):
    """View results for a specific class and term"""
    if not user_profile_approved(request.user):
        messages.error(request, 'Your account is not approved yet.')
        return redirect('home')

    school_class = get_object_or_404(SchoolClasses, pk=class_id)
    term = get_object_or_404(Term, pk=term_id)

    # Get result template for this class and term
    try:
        result_template = ResultTemplate.objects.get(
            school_class=school_class,
            term=term,
            is_active=True
        )
    except ResultTemplate.DoesNotExist:
        messages.error(request, f'No result template found for {school_class} - {term}')
        return redirect('results_home')

    # Get all students for this class and term, including historical students with results for the selected class.
    students = Student.objects.filter(
        Q(student_class=school_class, status='active') |
        Q(results__class_subject__school_class=school_class, results__term=term) |
        Q(term_results__term=term, term_results__result_template__school_class=school_class)
    ).distinct().order_by('surname', 'other_names')

    # Get results for each student
    student_results = []
    for student in students:
        results = StudentResult.objects.filter(
            student=student,
            term=term,
            result_template=result_template
        ).select_related('class_subject__subject')

        # Calculate term aggregates
        term_result, created = TermResult.objects.get_or_create(
            student=student,
            term=term,
            result_template=result_template,
            defaults={'is_complete': False}
        )

        if results.exists() and not term_result.is_complete:
            term_result.calculate_aggregates()

        student_results.append({
            'student': student,
            'results': results,
            'term_result': term_result,
        })

    can_print_broadsheet = False
    broadsheet_url = None

    if request.user.is_superuser or user_is_tenant_admin(request.user):
        can_print_broadsheet = True
        broadsheet_url = reverse('broadsheet', args=[class_id, term_id])
    elif user_is_staff(request.user):
        try:
            teacher = request.user.teacher_profile
            if ClassTeacher.objects.filter(teacher=teacher, school_class=school_class).exists():
                from school_classes.models import TeacherPermission
                if teacher_has_permission(teacher, 'print_broadsheet'):
                    can_print_broadsheet = True
                    broadsheet_url = reverse('teacher_print_broadsheet', args=[class_id, term_id])
        except Exception:
            pass

    context = {
        'school_class': school_class,
        'term': term,
        'result_template': result_template,
        'student_results': student_results,
        'can_modify': user_is_staff(request.user),
        'can_print_broadsheet': can_print_broadsheet,
        'broadsheet_url': broadsheet_url,
        'academic_sessions': Term.objects.filter(termresult__result_template__school_class=school_class).order_by('academic_year').values_list('academic_year', flat=True).distinct(),
        'selected_academic_session': request.GET.get('academic_session', '').strip(),
        'terms': Term.objects.filter(is_active=True).order_by('academic_year', 'name'),
        'selected_term': term.id if term else '',
        # Performance placeholders (calculated elsewhere or empty)
        'performance_summary': {},
        'performance_by_term': [],
        'top_subjects': [],
        'chart_labels': [],
        'chart_data': [],
    }

    return render(request, 'results/class_results.html', context)


@login_required
def student_report_card(request, student_id, term_id):
    """Generate individual student report card"""
    linked_student = getattr(request.user, 'student_profile', None)
    is_own_student = linked_student and linked_student.pk == student_id
    if not user_profile_approved(request.user) and not is_own_student:
        return _report_card_access_denied(request, 'Your account is not approved yet.')

    student = get_object_or_404(Student, pk=student_id)
    term = get_object_or_404(Term, pk=term_id)

    # Check if user can view this student's results
    if request.user.is_superuser or user_is_tenant_admin(request.user):
        pass
    elif is_own_student:
        pass
    elif user_is_staff(request.user):
        try:
            teacher = request.user.teacher_profile
            from school_classes.models import ClassTeacher
            if not ClassTeacher.objects.filter(teacher=teacher, school_class=student.student_class).exists():
                return _report_card_access_denied(request, 'You do not have permission to view this report card.')
        except Exception:
            return _report_card_access_denied(request, 'You do not have permission to view this report card.')
    else:
        return _report_card_access_denied(request, 'You do not have permission to view this report card.')

    # Get student results for the selected term, preserving historical class/template context.
    results = StudentResult.objects.filter(
        student=student,
        term=term
    ).select_related('class_subject__subject', 'result_template').order_by('class_subject__order')

    result_template = None
    if results.exists():
        result_template = results.first().result_template
    else:
        result_template = ResultTemplate.objects.filter(
            school_class=student.student_class,
            term=term,
            is_active=True
        ).first()

    term_result = None
    if result_template:
        term_result, created = TermResult.objects.get_or_create(
            student=student,
            term=term,
            defaults={'result_template': result_template, 'is_complete': False}
        )
    else:
        term_result = TermResult.objects.filter(student=student, term=term).first()

    if term_result and results.exists() and not term_result.is_complete:
        term_result.calculate_aggregates()

    # Build student performance analytics for individual report card charts
    published_results = results.filter(percentage__isnull=False)
    average_percentage = published_results.aggregate(avg=Avg('percentage'))['avg'] or 0
    result_count = published_results.count()

    performance_summary = {
        'result_count': result_count,
        'average_percentage': round(float(average_percentage), 2) if average_percentage else 0,
        'highest_percentage': published_results.aggregate(max_percent=Max('percentage'))['max_percent'] or 0,
        'lowest_percentage': published_results.aggregate(min_percent=Min('percentage'))['min_percent'] or 0,
    }

    chart_labels = [r.class_subject.subject.name for r in published_results]
    chart_data = [round(float(r.percentage or 0), 2) for r in published_results]
    chart_title = f'Subject Performance for {term.display_name} ({term.academic_year})'
    chart_series_label = 'Percentage'
    chart_type = 'bar'
    chart_colors = generate_distinct_chart_colors(len(chart_labels))

    top_subjects = published_results.order_by('-percentage')[:5]

    # Get student conduct record
    student_conduct = StudentConduct.objects.filter(
        student=student,
        term=term
    ).first()

    # Attendance summary for the term
    attendance_class = result_template.school_class if result_template else student.student_class
    attendance_records = AttendanceRecord.objects.filter(
        student=student,
        school_class=attendance_class,
        date__gte=term.start_date,
        date__lte=term.end_date
    ) if term.start_date and term.end_date else AttendanceRecord.objects.none()

    # Invoice and receipt details for the selected term or academic year
    invoices = []
    payments = []
    try:
        from payroll.models import StudentInvoice, StudentPayment
        invoices = StudentInvoice.objects.filter(
            student=student
        ).filter(
            Q(term=term) | Q(academic_session=term.academic_year)
        ).order_by('-issued_date')
        payments = StudentPayment.objects.filter(
            invoice__in=invoices
        ).order_by('-payment_date')
    except Exception:
        invoices = []
        payments = []

    # Calculate automatic attendance if records exist
    attendance_sessions = attendance_records.values('date').distinct().count()
    attended_sessions = sum(record.present_sessions for record in attendance_records)
    total_sessions = attendance_sessions * 2
    attendance_days_opened = AttendanceSession.objects.filter(
        school_class=attendance_class,
        date__gte=term.start_date,
        date__lte=term.end_date,
        day_type='school_day',
    ).values('date').distinct().count() if term.start_date and term.end_date else 0
    if attendance_days_opened == 0:
        attendance_days_opened = attendance_sessions
    attendance_days_present = attendance_records.filter(present=True).values('date').distinct().count()
    attendance_days_absent = max(attendance_days_opened - attendance_days_present, 0)
    attendance_percentage = round(
        attendance_days_present / attendance_days_opened * 100, 2
    ) if attendance_days_opened > 0 else None

    # Fallback to manual override stored on StudentConduct when automatic data missing
    if (attendance_percentage is None or attendance_sessions == 0) and student_conduct:
        if student_conduct.manual_attendance_percentage is not None:
            attendance_percentage = float(student_conduct.manual_attendance_percentage)
            attended_sessions = student_conduct.manual_attendance_sessions_attended or attended_sessions
            total_sessions = student_conduct.manual_attendance_total_sessions or total_sessions
            attendance_sessions = student_conduct.manual_attendance_days_marked or attendance_sessions
            attendance_days_opened = student_conduct.manual_attendance_days_marked or attendance_days_opened
            attendance_days_present = (attended_sessions + 1) // 2
            attendance_days_absent = max(attendance_days_opened - attendance_days_present, 0)

    # Determine whether we have attendance data to show (automatic or manual)
    has_attendance = attendance_days_opened > 0 or (attendance_sessions > 0) or (
        student_conduct is not None and getattr(student_conduct, 'manual_attendance_percentage', None) is not None
    ) or (attendance_percentage is not None)

    context = {
        'student': student,
        'report_card_class': result_template.school_class if result_template else student.student_class,
        'term': term,
        'result_template': result_template,
        'results': results,
        'term_result': term_result,
        'student_conduct': student_conduct,
        'attendance_records': attendance_records,
        'attendance_sessions': attendance_sessions,
        'attendance_days_opened': attendance_days_opened,
        'attendance_days_present': attendance_days_present,
        'attendance_days_absent': attendance_days_absent,
        'attendance_total_sessions': total_sessions,
        'attended_sessions': attended_sessions,
        'attendance_percentage': attendance_percentage,
        'has_attendance': has_attendance,
        'invoices': invoices,
        'payments': payments,
        'performance_summary': performance_summary,
        'top_subjects': list(top_subjects),
        'chart_labels': chart_labels,
        'chart_data': chart_data,
        'chart_title': chart_title,
        'chart_series_label': chart_series_label,
        'chart_type': chart_type,
        'chart_colors': chart_colors,
    }
    # Prepare a string for display that preserves 0 as valid value
    context['attendance_percentage_str'] = None if attendance_percentage is None else str(attendance_percentage)

    return render(request, 'results/student_report_card.html', context)


@login_required
def select_broadsheet(request):
    """Let administrators select a class, session, and term for a broadsheet."""
    if not (request.user.is_superuser or user_is_tenant_admin(request.user)):
        messages.error(request, 'Only administrators can generate class broadsheets.')
        return redirect('home')

    classes = SchoolClasses.objects.all().order_by('class_name')
    terms = Term.objects.order_by('academic_year', 'name')
    sessions = Term.objects.order_by('academic_year').values_list(
        'academic_year', flat=True
    ).distinct()

    class_id = request.GET.get('school_class', '').strip()
    term_id = request.GET.get('term', '').strip()
    academic_session = request.GET.get('academic_session', '').strip()

    if class_id or term_id or academic_session:
        selected_class = classes.filter(pk=class_id).first()
        selected_term = terms.filter(pk=term_id).first()
        if not selected_class or not selected_term or not academic_session:
            messages.error(request, 'Select a class, academic session, and term.')
        elif selected_term.academic_year != academic_session:
            messages.error(request, 'The selected term does not belong to that academic session.')
        else:
            query = {'academic_session': academic_session}
            score_filter = request.GET.get('score_filter', 'all').strip()
            if score_filter in ('above', 'below'):
                query['score_filter'] = score_filter
            if request.GET.get('show_decision') == '1':
                query['show_decision'] = '1'
            if request.GET.get('show_breakdown') == '1':
                query['show_breakdown'] = '1'
            return redirect(f"{reverse('broadsheet', args=[selected_class.pk, selected_term.pk])}?{urlencode(query)}")

    return render(request, 'results/select_broadsheet.html', {
        'classes': classes,
        'terms': terms,
        'sessions': sessions,
        'selected_class_id': class_id,
        'selected_term_id': term_id,
        'selected_academic_session': academic_session,
        'score_filter': request.GET.get('score_filter', 'all'),
        'show_decision': request.GET.get('show_decision') == '1',
        'show_breakdown': request.GET.get('show_breakdown') == '1',
    })


@login_required
def broadsheet(request, class_id, term_id):
    """Generate printable broadsheet for a class"""
    if not (request.user.is_superuser or user_is_tenant_admin(request.user) or user_is_staff(request.user)):
        messages.error(request, 'You do not have permission to view broadsheets.')
        return redirect('home')

    school_class = get_object_or_404(SchoolClasses, pk=class_id)
    term = get_object_or_404(Term, pk=term_id)
    academic_session = request.GET.get('academic_session', '').strip()
    score_filter = request.GET.get('score_filter', 'all').strip()
    if score_filter not in ('all', 'above', 'below'):
        score_filter = 'all'
    show_decision = request.GET.get('show_decision') == '1'
    show_breakdown = request.GET.get('show_breakdown') == '1'

    if academic_session and term.academic_year != academic_session:
        messages.error(request, 'The selected term does not belong to that academic session.')
        return redirect('select_broadsheet')
    academic_session = academic_session or term.academic_year

    # Get result template
    result_template = ResultTemplate.objects.filter(
        school_class=school_class,
        term=term,
        is_active=True,
    ).first()
    if not result_template:
        messages.error(request, f'No result template found for {school_class} - {term}')
        return redirect('results_home')

    # Get all subjects for this class
    class_subjects = ClassSubject.objects.filter(
        school_class=school_class
    ).select_related('subject').order_by('order')

    # Include historical students promoted out of this class after this term.
    students = Student.objects.filter(
        Q(student_class=school_class, status='active') |
        Q(results__class_subject__school_class=school_class, results__term=term) |
        Q(term_results__term=term, term_results__result_template__school_class=school_class)
    ).distinct().order_by(Lower('surname'), Lower('other_names'), 'admission_no')

    # Build broadsheet rows from the selected term only.
    broadsheet_data = []
    base_results_qs = StudentResult.objects.filter(
        term=term,
        result_template=result_template,
        class_subject__school_class=school_class
    )

    for student in students:
        student_data = {
            'student': student,
            'subject_scores': {},
            'term_result': None,
            'decision': '',
        }

        # Get results for each subject for this student
        for class_subject in class_subjects:
            result = base_results_qs.filter(
                student=student,
                class_subject=class_subject
            ).select_related('class_subject__subject').first()

            if result:
                student_data['subject_scores'][class_subject.subject.name] = {
                    'test_score': result.test_score,
                    'exam_score': result.exam_score,
                    'total_score': result.total_score,
                    'grade': result.grade,
                }
            else:
                student_data['subject_scores'][class_subject.subject.name] = None

        # Get term result
        student_results = base_results_qs.filter(student=student)
        term_result = TermResult.objects.filter(student=student, term=term).first()
        if not term_result and student_results.exists():
            term_result = TermResult.objects.create(
                student=student,
                term=term,
                result_template=result_template,
            )
        if term_result and student_results.exists() and not term_result.is_complete:
            term_result.calculate_aggregates()
        student_data['term_result'] = term_result
        average = term_result.average_percentage if term_result and term_result.average_percentage is not None else student_results.filter(
            student=student,
            percentage__isnull=False,
        ).aggregate(avg=Avg('percentage'))['avg']
        student_data['average_percentage'] = average
        student_data['decision'] = (
            'Promoted' if average is not None and average >= 50 else
            'Repeat' if average is not None else
            'N/A'
        )
        broadsheet_data.append(student_data)

    completed_averages = [
        item['average_percentage']
        for item in broadsheet_data
        if item['average_percentage'] is not None
    ]
    broadsheet_stats = {
        'above_50': sum(average >= 50 for average in completed_averages),
        'below_50': sum(average < 50 for average in completed_averages),
        'promoted': sum(average >= 50 for average in completed_averages),
        'repeated': sum(average < 50 for average in completed_averages),
    }

    if score_filter == 'above':
        broadsheet_data = [
            item for item in broadsheet_data
            if item['average_percentage'] is not None and item['average_percentage'] >= 50
        ]
    elif score_filter == 'below':
        broadsheet_data = [
            item for item in broadsheet_data
            if item['average_percentage'] is not None and item['average_percentage'] < 50
        ]

    # Aggregate performance summary for the class using the filtered results
    published_results = base_results_qs.filter(percentage__isnull=False)
    avg_pct = published_results.aggregate(avg=Avg('percentage'))['avg'] or 0
    result_count = published_results.count()

    performance_by_term = published_results.values(
        'term__id', 'term__display_name', 'term__academic_year'
    ).annotate(
        avg_percentage=Avg('percentage'),
        total_score=Sum('total_score')
    ).order_by('term__academic_year', 'term__name')

    top_subjects = published_results.values('class_subject__subject__name').annotate(
        avg_percentage=Avg('percentage')
    ).order_by('-avg_percentage')[:5]
    class_teachers = ClassTeacher.objects.filter(
        school_class=school_class,
        is_active=True,
    ).select_related('teacher__user', 'subject').order_by('-is_class_teacher', 'teacher__user__last_name')

    context = {
        'school_class': school_class,
        'term': term,
        'academic_session': academic_session,
        'term_start_date': term.start_date,
        'term_end_date': term.end_date,
        'result_template': result_template,
        'class_subjects': class_subjects,
        'broadsheet_data': broadsheet_data,
        'class_teachers': class_teachers,
        'score_filter': score_filter,
        'show_decision': show_decision,
        'show_breakdown': show_breakdown,
        'broadsheet_stats': broadsheet_stats,
        'academic_sessions': Term.objects.filter(termresult__result_template__school_class=school_class).order_by('academic_year').values_list('academic_year', flat=True).distinct(),
        'selected_academic_session': academic_session,
        'selected_term': term.id if term else '',
        'performance_summary': {
            'result_count': result_count,
            'average_percentage': round(float(avg_pct), 2) if avg_pct else 0,
            'highest_percentage': published_results.aggregate(max_percent=Max('percentage'))['max_percent'] or 0,
            'lowest_percentage': published_results.aggregate(min_percent=Min('percentage'))['min_percent'] or 0,
        },
        'performance_by_term': list(performance_by_term),
        'top_subjects': list(top_subjects),
        'chart_labels': [f"{item['term__display_name']} {item['term__academic_year']}" for item in performance_by_term],
        'chart_data': [round(float(item['avg_percentage'] or 0), 2) for item in performance_by_term],
    }

    return render(request, 'results/broadsheet.html', context)


@login_required
def student_results_by_admission(request):
    """Show students their own results; retain admission lookup for staff."""
    student = getattr(request.user, 'student_profile', None)
    if student:
        active_terms = Term.objects.filter(
            studentresult__student=student,
            studentresult__is_published=True,
        ).distinct().order_by('-academic_year', 'name')
        return render(request, 'results/student_results_lookup.html', {
            'student': student,
            'active_terms': active_terms,
            'is_student_lookup': True,
        })

    if request.method == 'POST':
        admission_no = request.POST.get('admission_no', '').strip()

        if not admission_no:
            messages.error(request, 'Please enter an admission number.')
            return redirect('home')

        try:
            student = Student.objects.get(admission_no=admission_no)
        except Student.DoesNotExist:
            messages.error(request, 'Student not found with this admission number.')
            return redirect('home')

        # Get active terms
        active_terms = Term.objects.filter(is_active=True)

        context = {
            'student': student,
            'active_terms': active_terms,
        }

        return render(request, 'results/student_results_lookup.html', context)

    return render(request, 'results/student_results_lookup.html')


# Legacy views for backward compatibility
@login_required
def report_card(request, student_id, exam_id):
    """Legacy view for backward compatibility"""
    messages.info(request, 'This feature has been updated. Please use the new results system.')
    return redirect('results_home')


@login_required
def promotions_list(request):
    if not (request.user.is_superuser or user_is_tenant_admin(request.user) or user_is_staff(request.user)):
        messages.error(request, 'You do not have permission to view promotions.')
        return redirect('home')

    promotions = Promotion.objects.select_related(
        'student', 'from_class', 'to_class', 'term'
    ).order_by('-promoted_date')

    classes = SchoolClasses.objects.all().order_by('class_name')
    terms = Term.objects.filter(is_active=True).order_by('academic_year', 'name')
    students = Student.objects.select_related('student_class').filter(status='active').order_by('surname', 'other_names', 'admission_no')

    selected_student_ids = []
    if request.method == 'POST':
        source_class_id = request.POST.get('source_class') or ''
        target_class_id = request.POST.get('target_class')
        term_id = request.POST.get('term')
        percentage_value = (request.POST.get('percentage') or '').strip()
        remarks = (request.POST.get('remarks') or '').strip()
        selected_student_ids = request.POST.getlist('student_ids')

        if not target_class_id and not selected_student_ids:
            if not source_class_id:
                messages.error(request, 'Choose a source class or select students individually.')
                return render(request, 'results/promotions_list.html', {
                    'promotions': promotions,
                    'classes': classes,
                    'terms': terms,
                    'students': students,
                    'selected_student_ids': selected_student_ids,
                })

            source_class = get_object_or_404(SchoolClasses, pk=source_class_id)
            target_class = get_next_school_class(source_class)
            if not target_class:
                messages.error(request, 'Unable to determine the next class for bulk promotion. Please select a destination class manually.')
                return render(request, 'results/promotions_list.html', {
                    'promotions': promotions,
                    'classes': classes,
                    'terms': terms,
                    'students': students,
                    'selected_student_ids': selected_student_ids,
                })
        elif not target_class_id:
            target_class = None
        else:
            target_class = get_object_or_404(SchoolClasses, pk=target_class_id)

        term = get_object_or_404(Term, pk=term_id) if term_id else terms.first()
        if not term:
            messages.error(request, 'No active term is available for promotion.')
            return render(request, 'results/promotions_list.html', {
                'promotions': promotions,
                'classes': classes,
                'terms': terms,
                'students': students,
                'selected_student_ids': selected_student_ids,
            })

        if target_class and source_class_id and str(source_class_id) == str(target_class_id):
            messages.error(request, 'The source class and destination class cannot be the same.')
            return render(request, 'results/promotions_list.html', {
                'promotions': promotions,
                'classes': classes,
                'terms': terms,
                'students': students,
                'selected_student_ids': selected_student_ids,
            })

        student_queryset = Student.objects.select_related('student_class').filter(status='active')
        if source_class_id:
            student_queryset = student_queryset.filter(student_class_id=source_class_id)
        if selected_student_ids:
            student_queryset = student_queryset.filter(pk__in=selected_student_ids)

        eligible_students = list(student_queryset.order_by('surname', 'other_names', 'admission_no'))

        if selected_student_ids:
            students_to_promote = [student for student in eligible_students if str(student.pk) in selected_student_ids]
        elif percentage_value:
            try:
                percentage = float(percentage_value)
            except ValueError:
                messages.error(request, 'Please enter a valid percentage value.')
                return render(request, 'results/promotions_list.html', {
                    'promotions': promotions,
                    'classes': classes,
                    'terms': terms,
                    'students': students,
                    'selected_student_ids': selected_student_ids,
                })

            if percentage <= 0 or percentage > 100:
                messages.error(request, 'Percentage must be between 1 and 100.')
                return render(request, 'results/promotions_list.html', {
                    'promotions': promotions,
                    'classes': classes,
                    'terms': terms,
                    'students': students,
                    'selected_student_ids': selected_student_ids,
                })

            if not eligible_students:
                messages.error(request, 'No students are available for promotion from the selected class.')
                return render(request, 'results/promotions_list.html', {
                    'promotions': promotions,
                    'classes': classes,
                    'terms': terms,
                    'students': students,
                    'selected_student_ids': selected_student_ids,
                })

            count = max(1, math.ceil(len(eligible_students) * percentage / 100))
            students_to_promote = eligible_students[:count]
        else:
            students_to_promote = eligible_students

        if not students_to_promote:
            messages.error(request, 'No students were selected for promotion.')
            return render(request, 'results/promotions_list.html', {
                'promotions': promotions,
                'classes': classes,
                'terms': terms,
                'students': students,
                'selected_student_ids': selected_student_ids,
            })

        promoted_count = 0
        skipped_without_next_class = 0
        for student in students_to_promote:
            current_class = student.student_class
            if not current_class:
                continue
            student_target_class = target_class or get_next_school_class(current_class)
            if not student_target_class:
                skipped_without_next_class += 1
                continue
            if current_class.id == student_target_class.id:
                continue

            student.student_class = student_target_class
            student.save(update_fields=['student_class'])
            Promotion.objects.create(
                student=student,
                from_class=current_class,
                to_class=student_target_class,
                term=term,
                remarks=remarks,
                promoted_by=request.user
            )
            promoted_count += 1

        if promoted_count:
            destination = str(target_class) if target_class else 'their next class level'
            messages.success(request, f'Successfully promoted {promoted_count} student(s) to {destination}.')
            if skipped_without_next_class:
                messages.warning(request, f'{skipped_without_next_class} student(s) could not be promoted because no next class exists.')
        elif skipped_without_next_class:
            messages.warning(request, 'No students were promoted because no next class exists for the selected students.')
        else:
            messages.info(request, 'No changes were made because the selected students were already in the destination class.')
        return redirect('promotions_list')

    return render(request, 'results/promotions_list.html', {
        'promotions': promotions,
        'classes': classes,
        'terms': terms,
        'students': students,
        'selected_student_ids': selected_student_ids,
    })


@login_required
def promote_student(request, student_id, exam_id):
    if not (request.user.is_superuser or user_is_tenant_admin(request.user) or user_is_staff(request.user)):
        messages.error(request, 'You do not have permission to promote students.')
        return redirect('home')

    student = get_object_or_404(Student, pk=student_id)
    classes = SchoolClasses.objects.exclude(pk=student.student_class_id).order_by('class_name') if student.student_class_id else SchoolClasses.objects.all().order_by('class_name')
    terms = Term.objects.filter(is_active=True).order_by('academic_year', 'name')

    if request.method == 'POST':
        target_class_id = request.POST.get('to_class')
        term_id = request.POST.get('term')
        remarks = (request.POST.get('remarks') or '').strip()

        if not target_class_id:
            messages.error(request, 'Please select a destination class.')
        else:
            target_class = get_object_or_404(SchoolClasses, pk=target_class_id)
            term = get_object_or_404(Term, pk=term_id) if term_id else (terms.first() if terms.exists() else None)
            if not term:
                messages.error(request, 'No active term is available for promotion.')
            elif student.student_class_id == target_class.id:
                messages.info(request, 'This student is already in the selected class.')
            else:
                current_class = student.student_class
                if current_class:
                    student.student_class = target_class
                    student.save(update_fields=['student_class'])
                    Promotion.objects.create(
                        student=student,
                        from_class=current_class,
                        to_class=target_class,
                        term=term,
                        remarks=remarks,
                        promoted_by=request.user
                    )
                    messages.success(request, f'{student.full_name()} was promoted to {target_class}.')
                else:
                    messages.error(request, 'The selected student does not currently belong to a class.')
        return redirect('promotions_list')

    return render(request, 'results/promote_student.html', {
        'student': student,
        'exam': None,
        'classes': classes,
        'terms': terms,
    })




# ==================== WEEKLY ASSESSMENT VIEWS ====================

@login_required
def weekly_assessment_dashboard(request):
    """Route student vs teacher to the correct weekly assessment dashboard."""
    if hasattr(request.user, 'student_profile'):
        return redirect('student_weekly_assessment_view')
    if request.user.is_superuser or user_is_tenant_admin(request.user) or hasattr(request.user, 'teacher_profile'):
        return redirect('teacher_weekly_assessment_view')
    messages.error(request, 'You do not have access to weekly assessments.')
    return redirect('home')


@login_required
def student_weekly_assessment_view(request):
    """Students can view subject-by-subject weekly assessment trends with filters."""
    student = getattr(request.user, 'student_profile', None)
    if not student:
        messages.error(request, 'You must be logged in as a student to access this page.')
        return redirect('home')

    academic_year = request.GET.get('academic_year', '').strip()
    term_id = request.GET.get('term', '').strip()
    subject_id = request.GET.get('subject', '').strip()
    week_from = request.GET.get('week_from', '').strip()
    week_to = request.GET.get('week_to', '').strip()

    qs = WeeklyAssessmentRecord.objects.filter(student=student)
    if academic_year:
        qs = qs.filter(academic_year=academic_year)
    if term_id:
        qs = qs.filter(term_id=term_id)
    if subject_id:
        qs = qs.filter(class_subject__subject_id=subject_id)
    if week_from:
        qs = qs.filter(week_number__gte=int(week_from))
    if week_to:
        qs = qs.filter(week_number__lte=int(week_to))

    qs = qs.select_related('class_subject__subject', 'term').order_by('assessment_date')

    total_score = qs.aggregate(total=Sum('total_score'))['total'] or 0
    average_percentage = qs.aggregate(avg=Avg('percentage'))['avg'] or 0
    highest = qs.aggregate(highest=Max('percentage'))['highest'] or 0
    lowest = qs.aggregate(lowest=Min('percentage'))['lowest'] or 100

    subject_breakdown = list(
        qs.values('class_subject__subject__name')
        .annotate(
            avg_percentage=Avg('percentage'),
            total_score=Sum('total_score'),
            occurrences=Count('id')
        )
        .order_by('-avg_percentage')
    )

    chart_labels, chart_data = build_weekly_assessment_chart_data(
        qs,
        academic_year=academic_year,
        term_id=term_id,
        subject_id=subject_id,
        week_from=week_from,
        week_to=week_to,
    )

    context = {
        'student': student,
        'records': qs,
        'academic_years': WeeklyAssessmentRecord.objects.filter(student=student).values_list('academic_year', flat=True).distinct(),
        'terms': Term.objects.filter(weekly_assessments__student=student).distinct().order_by('academic_year', 'name'),
        'subjects': student.student_class.assigned_subjects.select_related('subject').order_by('subject__name') if student.student_class else [],
        'selected_academic_year': academic_year,
        'selected_term': term_id,
        'selected_subject': subject_id,
        'selected_week_from': week_from,
        'selected_week_to': week_to,
        'total_score': total_score,
        'average_percentage': float(average_percentage),
        'highest_percentage': float(highest),
        'lowest_percentage': float(lowest),
        'chart_labels': chart_labels,
        'chart_data': chart_data,
        'subject_breakdown': subject_breakdown,
    }
    return render(request, 'results/weekly_assessment_dashboard.html', context)


@login_required
def teacher_weekly_assessment_view(request):
    """Teachers and admins record and monitor weekly assessment scores for their classes."""
    try:
        teacher = request.user.teacher_profile
    except AttributeError:
        teacher = None

    if not (request.user.is_superuser or user_is_tenant_admin(request.user) or teacher):
        messages.error(request, 'You do not have access to weekly assessment records.')
        return redirect('home')

    if request.user.is_superuser or user_is_tenant_admin(request.user):
        class_qs = SchoolClasses.objects.all().order_by('class_name')
    else:
        from school_classes.models import ClassTeacher
        class_qs = SchoolClasses.objects.filter(
            teachers__teacher=teacher,
            teachers__is_active=True
        ).distinct().order_by('class_name')

    class_id = request.GET.get('class_id') or request.POST.get('class_id')
    term_id = request.GET.get('term') or request.POST.get('term')
    subject_id = request.GET.get('subject') or request.POST.get('subject')
    student_id = request.GET.get('student') or request.POST.get('student')
    week_number = request.GET.get('week_number') or request.POST.get('week_number') or '1'
    assessment_date = request.GET.get('assessment_date') or request.POST.get('assessment_date') or str(date.today())

    if class_id:
        school_class = get_object_or_404(SchoolClasses, pk=class_id)
    elif class_qs.exists():
        school_class = class_qs.first()
        class_id = str(school_class.id)
    else:
        school_class = None

    if school_class:
        students = Student.objects.filter(student_class=school_class, status='active').order_by('surname', 'other_names')
        class_subjects = ClassSubject.objects.filter(school_class=school_class).select_related('subject').order_by('order', 'subject__name')
    else:
        students = Student.objects.none()
        class_subjects = ClassSubject.objects.none()

    selected_term = get_object_or_404(Term, pk=term_id) if term_id else (Term.objects.filter(is_active=True).first() if Term.objects.filter(is_active=True).exists() else None)
    if selected_term and not term_id:
        term_id = str(selected_term.id)

    if request.method == 'POST' and school_class and selected_term:
        saved_records = 0
        for student in students:
            for class_subject in class_subjects:
                field_name = f'score_{student.pk}_{class_subject.pk}'
                if field_name not in request.POST:
                    continue
                score_value = (request.POST.get(field_name) or '').strip()
                if score_value == '':
                    continue
                try:
                    score = Decimal(score_value)
                except InvalidOperation:
                    messages.error(request, f'Invalid score entered for {student.full_name()} in {class_subject.subject.name}.')
                    continue
                out_of_value = request.POST.get(f'out_of_{student.pk}_{class_subject.pk}', str(class_subject.subject.max_score if hasattr(class_subject.subject, 'max_score') else 100)).strip() or '100'
                try:
                    out_of = Decimal(out_of_value)
                except InvalidOperation:
                    out_of = Decimal('100')
                if out_of <= 0:
                    out_of = Decimal('100')
                record, _ = WeeklyAssessmentRecord.objects.get_or_create(
                    student=student,
                    class_subject=class_subject,
                    term=selected_term,
                    academic_year=selected_term.academic_year,
                    week_number=int(request.POST.get('week_number') or week_number),
                    defaults={'assessment_date': request.POST.get('assessment_date') or date.today(), 'score': 0, 'out_of': out_of, 'created_by': request.user}
                )
                record.score = score
                record.out_of = out_of
                record.assessment_date = request.POST.get('assessment_date') or record.assessment_date or date.today()
                record.assessment_type = request.POST.get(f'type_{student.pk}_{class_subject.pk}', record.assessment_type)
                record.remarks = request.POST.get(f'remarks_{student.pk}_{class_subject.pk}', record.remarks or '')
                record.created_by = request.user
                record.save()
                saved_records += 1
        if saved_records:
            messages.success(request, f'Saved {saved_records} weekly assessment record(s).')
        return redirect(f"{request.path}?class_id={class_id}&term={term_id}&week_number={week_number}&assessment_date={assessment_date}")

    assessment_qs = WeeklyAssessmentRecord.objects.filter(class_subject__school_class=school_class) if school_class else WeeklyAssessmentRecord.objects.none()
    if selected_term:
        assessment_qs = assessment_qs.filter(term=selected_term)
    if student_id:
        assessment_qs = assessment_qs.filter(student_id=student_id)
    if subject_id:
        assessment_qs = assessment_qs.filter(class_subject__subject_id=subject_id)
    if week_number:
        assessment_qs = assessment_qs.filter(week_number=int(week_number))

    assessment_qs = assessment_qs.select_related('student', 'class_subject__subject', 'term').order_by('assessment_date', 'student__surname')

    chart_labels, chart_data = build_weekly_assessment_chart_data(
        assessment_qs,
        academic_year='',
        term_id=term_id,
        subject_id=subject_id,
        week_from='',
        week_to='',
        week_number=week_number,
    )

    context = {
        'teacher': teacher,
        'classes': class_qs,
        'school_class': school_class,
        'selected_class': class_id,
        'terms': Term.objects.filter(is_active=True).order_by('academic_year', 'name'),
        'selected_term': term_id,
        'students': students,
        'class_subjects': class_subjects,
        'selected_student': student_id,
        'selected_subject': subject_id,
        'current_week': week_number,
        'assessment_date': assessment_date,
        'records': assessment_qs,
        'chart_labels': chart_labels,
        'chart_data': chart_data,
        'chart_title': f'Weekly Assessment Summary for {school_class}' if school_class else 'Weekly Assessment Summary',
        'chart_series_label': 'Average %',
    }
    return render(request, 'results/weekly_assessment_dashboard.html', context)


@login_required
def bulk_weekly_assessment_entry(request, class_id, term_id):
    """Bulk entry form for weekly assessments for a class and term."""
    try:
        teacher = request.user.teacher_profile
    except AttributeError:
        teacher = None

    if not (request.user.is_superuser or user_is_tenant_admin(request.user) or teacher):
        messages.error(request, 'You do not have access to weekly assessment bulk entry.')
        return redirect('home')

    school_class = get_object_or_404(SchoolClasses, pk=class_id)
    term = get_object_or_404(Term, pk=term_id)

    if not (request.user.is_superuser or user_is_tenant_admin(request.user)):
        from school_classes.models import ClassTeacher
        if not ClassTeacher.objects.filter(teacher=teacher, school_class=school_class, is_active=True).exists():
            messages.error(request, 'You are not assigned to this class.')
            return redirect('home')

    students = Student.objects.filter(student_class=school_class, status='active').order_by('surname', 'other_names')
    class_subjects = ClassSubject.objects.filter(school_class=school_class).select_related('subject').order_by('order', 'subject__name')
    week_number = request.POST.get('week_number') or request.GET.get('week_number') or '1'
    assessment_date = request.POST.get('assessment_date') or request.GET.get('assessment_date') or str(date.today())

    records_by_student_subject = {}
    for record in WeeklyAssessmentRecord.objects.filter(
        class_subject__school_class=school_class,
        term=term,
        week_number=int(week_number),
    ).select_related('class_subject__subject', 'student'):
        records_by_student_subject.setdefault(record.student_id, {})[record.class_subject_id] = record

    if request.method == 'POST':
        saved_records = 0
        for student in students:
            for class_subject in class_subjects:
                score_key = f'score_{student.pk}_{class_subject.pk}'
                out_of_key = f'out_of_{student.pk}_{class_subject.pk}'
                assessment_type_key = f'assessment_type_{student.pk}_{class_subject.pk}'
                remarks_key = f'remarks_{student.pk}_{class_subject.pk}'
                score_present = score_key in request.POST and (request.POST.get(score_key) or '').strip() != ''
                out_of_present = out_of_key in request.POST and (request.POST.get(out_of_key) or '').strip() != ''
                assessment_type_present = assessment_type_key in request.POST
                remarks_present = remarks_key in request.POST

                if not (score_present or out_of_present or assessment_type_present or remarks_present):
                    continue

                record, _ = WeeklyAssessmentRecord.objects.get_or_create(
                    student=student,
                    class_subject=class_subject,
                    term=term,
                    academic_year=term.academic_year,
                    week_number=int(request.POST.get('week_number') or week_number),
                    defaults={'assessment_date': request.POST.get('assessment_date') or assessment_date, 'score': 0, 'out_of': 100, 'created_by': request.user}
                )

                if score_present:
                    score_value = (request.POST.get(score_key) or '').strip()
                    try:
                        record.score = Decimal(score_value)
                    except InvalidOperation:
                        messages.error(request, f'Invalid score entered for {student.full_name()} in {class_subject.subject.name}.')
                        continue
                else:
                    record.score = record.score or Decimal('0')

                out_of_value = (request.POST.get(out_of_key, str(record.out_of or class_subject.subject.max_score if hasattr(class_subject.subject, 'max_score') else 100)) or str(record.out_of or 100)).strip()
                try:
                    record.out_of = Decimal(out_of_value)
                except InvalidOperation:
                    record.out_of = Decimal(str(record.out_of or 100))
                if record.out_of <= 0:
                    record.out_of = Decimal('100')

                record.assessment_date = request.POST.get('assessment_date') or record.assessment_date or date.today()
                if assessment_type_present:
                    record.assessment_type = request.POST.get(assessment_type_key, record.assessment_type)
                if remarks_present:
                    record.remarks = request.POST.get(remarks_key, record.remarks or '')
                record.created_by = request.user
                record.save()
                saved_records += 1

        if saved_records:
            messages.success(request, f'Saved {saved_records} weekly assessment record(s).')
        return redirect('teacher_weekly_assessment_view')

    context = {
        'school_class': school_class,
        'term': term,
        'students': students,
        'class_subjects': class_subjects,
        'records_by_student_subject': records_by_student_subject,
        'week_number': week_number,
        'assessment_date': assessment_date,
    }
    return render(request, 'results/bulk_weekly_assessment_entry.html', context)


@login_required
def edit_weekly_assessment_record(request, pk):
    """Edit an individual weekly assessment record."""
    record = get_object_or_404(WeeklyAssessmentRecord, pk=pk)
    if not (request.user.is_superuser or user_is_tenant_admin(request.user) or (hasattr(request.user, 'teacher_profile') and record.class_subject.school_class.teachers.filter(teacher=request.user.teacher_profile).exists())):
        messages.error(request, 'You do not have permission to edit this record.')
        return redirect('home')

    if request.method == 'POST':
        try:
            record.score = Decimal(str(request.POST.get('score', record.score)))
            record.out_of = Decimal(str(request.POST.get('out_of', record.out_of)))
        except InvalidOperation:
            messages.error(request, 'Please enter valid score values.')
            return render(request, 'results/weekly_assessment_record_form.html', {'record': record})
        record.assessment_date = request.POST.get('assessment_date', record.assessment_date)
        record.remarks = request.POST.get('remarks', record.remarks)
        record.assessment_type = request.POST.get('assessment_type', record.assessment_type)
        record.save()
        messages.success(request, 'Weekly assessment updated successfully.')
        return redirect('teacher_weekly_assessment_view')

    context = {'record': record}
    return render(request, 'results/weekly_assessment_record_form.html', context)


@login_required
def delete_weekly_assessment_record(request, pk):
    """Delete a weekly assessment record."""
    record = get_object_or_404(WeeklyAssessmentRecord, pk=pk)
    if not (request.user.is_superuser or user_is_tenant_admin(request.user) or (hasattr(request.user, 'teacher_profile') and record.class_subject.school_class.teachers.filter(teacher=request.user.teacher_profile).exists())):
        messages.error(request, 'You do not have permission to delete this record.')
        return redirect('home')
    record.delete()
    messages.success(request, 'Weekly assessment record deleted.')
    return redirect('teacher_weekly_assessment_view')


def teacher_has_permission(teacher, permission_code):
    """Check if teacher has specific permission"""
    from school_classes.models import TeacherPermission
    try:
        perm = TeacherPermission.objects.filter(
            teacher=teacher,
            permission=permission_code,
            is_granted=True
        ).exists()
        return perm
    except:
        return False


@login_required
@login_required
def teacher_results_list(request):
    """Teachers view results for their classes"""
    if not user_is_staff(request.user):
        messages.error(request, 'You must be a teacher to access this page.')
        return redirect('home')

    try:
        teacher = request.user.teacher_profile
    except:
        messages.error(request, 'You must be a teacher to access this page.')
        return redirect('home')

    # Get classes assigned to this teacher
    from school_classes.models import ClassTeacher
    assigned_classes = ClassTeacher.objects.filter(
        teacher=teacher,
        is_active=True
    ).values_list('school_class_id', flat=True).distinct()

    # Get terms
    terms = Term.objects.filter(is_active=True).order_by('academic_year')

    context = {
        'assigned_classes': SchoolClasses.objects.filter(id__in=assigned_classes),
        'terms': terms,
    }

    return render(request, 'teachers/results/teacher_results_list.html', context)


@login_required
def teacher_class_results(request, class_id, term_id):
    """Teachers view results for a specific class"""
    try:
        teacher = request.user.teacher_profile
    except:
        messages.error(request, 'You must be a teacher to access this page.')
        return redirect('home')

    if not teacher_has_permission(teacher, 'view_results'):
        messages.error(request, 'You do not have permission to view results.')
        return redirect('home')

    school_class = get_object_or_404(SchoolClasses, pk=class_id)
    term = get_object_or_404(Term, pk=term_id)

    # Verify teacher is assigned to this class
    from school_classes.models import ClassTeacher
    if not ClassTeacher.objects.filter(teacher=teacher, school_class=school_class).exists():
        messages.error(request, 'You are not assigned to this class.')
        return redirect('teacher_results_list')

    # Get result template
    try:
        result_template = ResultTemplate.objects.get(
            school_class=school_class,
            term=term,
            is_active=True
        )
    except ResultTemplate.DoesNotExist:
        messages.error(request, f'No result template found for {school_class} - {term}')
        return redirect('teacher_results_list')

    # Include students who have results for this class and term, even if promoted.
    students = Student.objects.filter(
        Q(student_class=school_class, status='active') |
        Q(results__class_subject__school_class=school_class, results__term=term) |
        Q(term_results__term=term, term_results__result_template__school_class=school_class)
    ).distinct().order_by('surname', 'other_names')

    # Get results for each student
    student_results = []
    for student in students:
        results = StudentResult.objects.filter(
            student=student,
            term=term,
            result_template=result_template
        ).select_related('class_subject__subject')

        term_result, created = TermResult.objects.get_or_create(
            student=student,
            term=term,
            result_template=result_template,
            defaults={'is_complete': False}
        )

        if results.exists() and not term_result.is_complete:
            term_result.calculate_aggregates()

        student_results.append({
            'student': student,
            'results': results,
            'term_result': term_result,
        })

    # Build class performance analytics for teacher chart display
    published_results = StudentResult.objects.filter(
        class_subject__school_class=school_class,
        term=term,
        result_template=result_template,
        percentage__isnull=False,
    )
    avg_pct = published_results.aggregate(avg=Avg('percentage'))['avg'] or 0
    result_count = published_results.count()

    performance_summary = {
        'result_count': result_count,
        'average_percentage': round(float(avg_pct), 2) if avg_pct else 0,
        'highest_percentage': published_results.aggregate(max_percent=Max('percentage'))['max_percent'] or 0,
        'lowest_percentage': published_results.aggregate(min_percent=Min('percentage'))['min_percent'] or 0,
    }

    top_subjects = published_results.values('class_subject__subject__name').annotate(
        avg_percentage=Avg('percentage')
    ).order_by('-avg_percentage')[:5]

    chart_labels = [item['class_subject__subject__name'] for item in top_subjects]
    chart_data = [round(float(item['avg_percentage'] or 0), 2) for item in top_subjects]
    chart_type = 'bar'
    chart_title = f'Class Subject Performance for {school_class} - {term.display_name}'
    chart_series_label = 'Average Percentage'
    chart_x_label = 'Subject'
    chart_colors = generate_distinct_chart_colors(len(chart_labels))

    can_print_broadsheet = False
    broadsheet_url = None
    from school_classes.models import TeacherPermission
    if teacher_has_permission(teacher, 'print_broadsheet'):
        if ClassTeacher.objects.filter(teacher=teacher, school_class=school_class).exists():
            can_print_broadsheet = True
            broadsheet_url = reverse('teacher_print_broadsheet', args=[class_id, term_id])

    context = {
        'school_class': school_class,
        'term': term,
        'result_template': result_template,
        'student_results': student_results,
        'can_edit': True,  # Show bulk entry button if teacher is assigned to class
        'can_print': teacher_has_permission(teacher, 'print_results'),
        'can_print_broadsheet': can_print_broadsheet,
        'broadsheet_url': broadsheet_url,
        'performance_summary': performance_summary,
        'top_subjects': list(top_subjects),
        'chart_labels': chart_labels,
        'chart_data': chart_data,
        'chart_title': chart_title,
        'chart_series_label': chart_series_label,
        'chart_x_label': chart_x_label,
        'chart_type': chart_type,
        'chart_colors': chart_colors,
    }

    return render(request, 'teachers/results/teacher_class_results.html', context)


@login_required
def teacher_edit_student_result(request, result_id):
    """Teachers edit student result scores with modern interface"""
    try:
        teacher = request.user.teacher_profile
    except:
        messages.error(request, 'You must be a teacher to access this page.')
        return redirect('home')

    if not teacher_has_permission(teacher, 'edit_results'):
        messages.error(request, 'You do not have permission to edit results.')
        return redirect('home')

    result = get_object_or_404(StudentResult, pk=result_id)

    # Verify teacher is assigned to this class
    from school_classes.models import ClassTeacher
    if not ClassTeacher.objects.filter(
        teacher=teacher,
        school_class=result.class_subject.school_class
    ).exists():
        messages.error(request, 'You are not authorized to edit this result.')
        return redirect('home')

    if request.method == 'POST':
        try:
            test_score = request.POST.get('test_score')
            exam_score = request.POST.get('exam_score')
            
            # Validate scores
            if test_score:
                test_score = float(test_score)
                if test_score < 0 or test_score > result.result_template.test_max_score:
                    messages.error(request, f'Test score must be between 0 and {result.result_template.test_max_score}')
                    return render(request, 'teachers/results/edit_student_result.html', get_result_context(result))
                result.test_score = test_score
            
            if exam_score:
                exam_score = float(exam_score)
                if exam_score < 0 or exam_score > result.result_template.exam_max_score:
                    messages.error(request, f'Exam score must be between 0 and {result.result_template.exam_max_score}')
                    return render(request, 'teachers/results/edit_student_result.html', get_result_context(result))
                result.exam_score = exam_score
            
            result.entered_by = request.user
            result.save()
            
            # Calculate aggregates for the individual result and mark term aggregates stale
            result.calculate_aggregates()
            TermResult.objects.filter(
                student=result.student,
                term=result.term,
                result_template=result.result_template
            ).update(is_complete=False, completed_at=None)

            messages.success(request, f'Result for {result.student.get_full_name} in {result.class_subject.subject.name} updated successfully.')
            return redirect('teacher_class_results', class_id=result.class_subject.school_class.id, term_id=result.term.id)
        
        except ValueError:
            messages.error(request, 'Invalid score value. Please enter numeric values.')
            return render(request, 'teachers/results/edit_student_result.html', get_result_context(result))
        except Exception as e:
            messages.error(request, f'Error saving result: {str(e)}')
            return render(request, 'teachers/results/edit_student_result.html', get_result_context(result))

    context = get_result_context(result)
    return render(request, 'teachers/results/edit_student_result.html', context)


def get_result_context(result):
    """Helper function to build result editing context"""
    return {
        'result': result,
        'student': result.student,
        'subject': result.class_subject.subject,
        'class': result.class_subject.school_class,
        'term': result.term,
        'template': result.result_template,
        'grade_scale': result.result_template.grade_scale,
        'max_test_score': float(result.result_template.test_max_score),
        'max_exam_score': float(result.result_template.exam_max_score),
        'test_weight': 100 * float(result.result_template.test_max_score) / (
            float(result.result_template.test_max_score) + float(result.result_template.exam_max_score)
        ),
        'exam_weight': 100 * float(result.result_template.exam_max_score) / (
            float(result.result_template.test_max_score) + float(result.result_template.exam_max_score)
        ),
    }


@login_required
def teacher_print_results(request, student_id, term_id):
    """Print student results (printable format)"""
    try:
        teacher = request.user.teacher_profile
    except:
        messages.error(request, 'You must be a teacher to access this page.')
        return redirect('home')

    if not teacher_has_permission(teacher, 'print_results'):
        messages.error(request, 'You do not have permission to print results.')
        return redirect('home')

    student = get_object_or_404(Student, pk=student_id)
    term = get_object_or_404(Term, pk=term_id)

    # Verify teacher is assigned to student's class
    from school_classes.models import ClassTeacher
    if not ClassTeacher.objects.filter(teacher=teacher, school_class=student.student_class).exists():
        messages.error(request, 'You are not authorized to print this result.')
        return redirect('home')

    # Get result template
    try:
        result_template = ResultTemplate.objects.get(
            school_class=student.student_class,
            term=term,
            is_active=True
        )
    except ResultTemplate.DoesNotExist:
        messages.error(request, 'No results available for this term.')
        return redirect('home')

    results = StudentResult.objects.filter(
        student=student,
        term=term,
        result_template=result_template
    ).select_related('class_subject__subject').order_by('class_subject__order')

    term_result, created = TermResult.objects.get_or_create(
        student=student,
        term=term,
        result_template=result_template,
        defaults={'is_complete': False}
    )

    if results.exists() and not term_result.is_complete:
        term_result.calculate_aggregates()

    context = {
        'student': student,
        'term': term,
        'result_template': result_template,
        'results': results,
        'term_result': term_result,
    }

    return render(request, 'teachers/results/print_results.html', context)


@login_required
def bulk_result_entry(request, class_id, term_id):
    """Bulk entry for class results with spreadsheet UI"""
    try:
        teacher = request.user.teacher_profile
    except:
        messages.error(request, 'You must be a teacher to access this page.')
        return redirect('home')

    school_class = get_object_or_404(SchoolClasses, pk=class_id)
    term = get_object_or_404(Term, pk=term_id)

    # Verify teacher is assigned to this class
    from school_classes.models import ClassTeacher
    if not ClassTeacher.objects.filter(teacher=teacher, school_class=school_class).exists():
        messages.error(request, 'You are not authorized to manage results for this class.')
        return redirect('home')

    # Get result template
    try:
        result_template = ResultTemplate.objects.get(
            school_class=school_class,
            term=term,
            is_active=True
        )
    except ResultTemplate.DoesNotExist:
        messages.error(request, f'No result template found for {school_class} - {term}')
        return redirect('teacher_results_list')

    # Get students and subjects
    students = Student.objects.filter(
        student_class=school_class,
        status='active'
    ).order_by('surname', 'other_names')

    class_subjects = ClassSubject.objects.filter(
        school_class=school_class
    ).select_related('subject').order_by('order')

    # Build results lookup: {student_id: {subject_id: result_obj}}
    results_by_student_subject = {student.id: {} for student in students}
    student_results = StudentResult.objects.filter(
        student__in=students,
        class_subject__in=class_subjects,
        term=term,
        result_template=result_template
    ).select_related('class_subject')

    for result in student_results:
        results_by_student_subject.setdefault(result.student_id, {})[result.class_subject_id] = result

    # Build conduct lookup: {student_id: conduct_obj}
    conduct_by_student = {
        conduct.student_id: conduct
        for conduct in StudentConduct.objects.filter(
            student__in=students,
            term=term
        )
    }
    for student in students:
        conduct_by_student.setdefault(student.id, None)

    if request.method == 'POST':
        # Process POST data and save results
        updated_student_ids = set()
        for student in students:
            for class_subject in class_subjects:
                test_field_name = f"test_{student.id}_{class_subject.id}"
                exam_field_name = f"exam_{student.id}_{class_subject.id}"

                test_score = request.POST.get(test_field_name, '').strip()
                exam_score = request.POST.get(exam_field_name, '').strip()

                # Convert to float if not empty
                try:
                    test_score = float(test_score) if test_score else None
                    exam_score = float(exam_score) if exam_score else None
                except ValueError:
                    continue

                if test_score is not None or exam_score is not None:
                    result, created = StudentResult.objects.get_or_create(
                        student=student,
                        class_subject=class_subject,
                        term=term,
                        result_template=result_template
                    )
                    
                    if test_score is not None:
                        result.test_score = test_score
                    if exam_score is not None:
                        result.exam_score = exam_score
                    
                    result.entered_by = request.user
                    result.save()
                    updated_student_ids.add(student.id)

            # Save conduct data for each student
            attendance = request.POST.get(f'attendance_{student.id}', '').strip()
            conduct = request.POST.get(f'conduct_{student.id}', '').strip()
            punctuality = request.POST.get(f'punctuality_{student.id}', '').strip()
            attentiveness = request.POST.get(f'attentiveness_{student.id}', '').strip()
            participation = request.POST.get(f'participation_{student.id}', '').strip()
            teacher_notes = request.POST.get(f'teacher_notes_{student.id}', '').strip()

            # Only save if at least one conduct field has data
            if any([attendance, conduct, punctuality, attentiveness, participation, teacher_notes]):
                student_conduct, created = StudentConduct.objects.get_or_create(
                    student=student,
                    term=term
                )
                
                if attendance:
                    student_conduct.attendance = attendance
                if conduct:
                    student_conduct.conduct = conduct
                if punctuality:
                    student_conduct.punctuality = punctuality
                if attentiveness:
                    student_conduct.attentiveness = attentiveness
                if participation:
                    student_conduct.participation = participation
                if teacher_notes:
                    student_conduct.teacher_notes = teacher_notes

                # Manual attendance override fields
                manual_att_pct = request.POST.get(f'manual_attendance_percentage_{student.id}', '').strip()
                manual_sessions_attended = request.POST.get(f'manual_attendance_sessions_attended_{student.id}', '').strip()
                manual_total_sessions = request.POST.get(f'manual_attendance_total_sessions_{student.id}', '').strip()
                manual_days_marked = request.POST.get(f'manual_attendance_days_marked_{student.id}', '').strip()
                manual_note = request.POST.get(f'manual_attendance_note_{student.id}', '').strip()

                if manual_att_pct != '':
                    try:
                        student_conduct.manual_attendance_percentage = float(manual_att_pct)
                    except ValueError:
                        pass
                if manual_sessions_attended != '':
                    try:
                        student_conduct.manual_attendance_sessions_attended = int(manual_sessions_attended)
                    except ValueError:
                        pass
                if manual_total_sessions != '':
                    try:
                        student_conduct.manual_attendance_total_sessions = int(manual_total_sessions)
                    except ValueError:
                        pass
                if manual_days_marked != '':
                    try:
                        student_conduct.manual_attendance_days_marked = int(manual_days_marked)
                    except ValueError:
                        pass
                if manual_note != '':
                    student_conduct.manual_attendance_note = manual_note
                
                student_conduct.entered_by = request.user
                student_conduct.save()

        if updated_student_ids:
            TermResult.objects.filter(
                student_id__in=updated_student_ids,
                term=term,
                result_template=result_template
            ).update(is_complete=False, completed_at=None)

        messages.success(request, f'✓ Results and conduct records saved successfully for {len(students)} students!')
        return redirect('teacher_class_results', class_id=class_id, term_id=term_id)

    context = {
        'school_class': school_class,
        'term': term,
        'result_template': result_template,
        'students': students,
        'class_subjects': class_subjects,
        'results_by_student_subject': results_by_student_subject,
        'conduct_by_student': conduct_by_student,
    }

    return render(request, 'results/bulk_result_entry.html', context)


@login_required
def teacher_print_broadsheet(request, class_id, term_id):
    """Print class broadsheet"""
    try:
        teacher = request.user.teacher_profile
    except:
        messages.error(request, 'You must be a teacher to access this page.')
        return redirect('home')

    if not teacher_has_permission(teacher, 'print_broadsheet'):
        messages.error(request, 'You do not have permission to print broadsheet.')
        return redirect('home')

    school_class = get_object_or_404(SchoolClasses, pk=class_id)
    term = get_object_or_404(Term, pk=term_id)

    # Verify teacher is assigned to this class
    from school_classes.models import ClassTeacher
    if not ClassTeacher.objects.filter(teacher=teacher, school_class=school_class).exists():
        messages.error(request, 'You are not assigned to this class.')
        return redirect('home')

    # Get result template
    try:
        result_template = ResultTemplate.objects.get(
            school_class=school_class,
            term=term,
            is_active=True
        )
    except ResultTemplate.DoesNotExist:
        messages.error(request, f'No result template found for {school_class} - {term}')
        return redirect('home')

    # Get all subjects
    class_subjects = ClassSubject.objects.filter(
        school_class=school_class
    ).select_related('subject').order_by('order')

    # Get all students
    students = Student.objects.filter(
        student_class=school_class,
        status='active'
    ).order_by('surname', 'other_names')

    # Build broadsheet data
    broadsheet_data = []
    for student in students:
        student_data = {
            'student': student,
            'subject_scores': {},
            'term_result': None,
        }

        for class_subject in class_subjects:
            try:
                result = StudentResult.objects.get(
                    student=student,
                    class_subject=class_subject,
                    term=term,
                    result_template=result_template
                )
                student_data['subject_scores'][class_subject.subject.name] = {
                    'test_score': result.test_score,
                    'exam_score': result.exam_score,
                    'total_score': result.total_score,
                    'grade': result.grade,
                }
            except StudentResult.DoesNotExist:
                student_data['subject_scores'][class_subject.subject.name] = None

        try:
            term_result = TermResult.objects.get(
                student=student,
                term=term,
                result_template=result_template
            )
            if not term_result.is_complete:
                term_result.calculate_aggregates()
            student_data['term_result'] = term_result
        except TermResult.DoesNotExist:
            pass

        broadsheet_data.append(student_data)

    context = {
        'school_class': school_class,
        'term': term,
        'result_template': result_template,
        'class_subjects': class_subjects,
        'broadsheet_data': broadsheet_data,
    }

    return render(request, 'teachers/results/print_broadsheet.html', context)


# ==================== TEACHER: REPORT CARD COMMENTS ====================

@login_required
def teacher_edit_report_card(request, student_id, term_id):
    """Teachers edit/add comments to student report cards"""
    try:
        teacher = request.user.teacher_profile
    except:
        messages.error(request, 'You must be a teacher to access this page.')
        return redirect('home')

    if not teacher_has_permission(teacher, 'edit_results'):
        messages.error(request, 'You do not have permission to edit report cards.')
        return redirect('home')

    student = get_object_or_404(Student, pk=student_id)
    term = get_object_or_404(Term, pk=term_id)

    # Verify teacher is assigned to student's class
    from school_classes.models import ClassTeacher
    if not ClassTeacher.objects.filter(teacher=teacher, school_class=student.student_class).exists():
        messages.error(request, 'You are not authorized to edit this report card.')
        return redirect('home')

    # Get result template
    try:
        result_template = ResultTemplate.objects.get(
            school_class=student.student_class,
            term=term,
            is_active=True
        )
    except ResultTemplate.DoesNotExist:
        messages.error(request, 'No results available for this term.')
        return redirect('home')

    # Get or create term result
    term_result, created = TermResult.objects.get_or_create(
        student=student,
        term=term,
        result_template=result_template,
        defaults={'is_complete': False}
    )

    # Get existing comment or create new form
    report_comment = ReportCardComment.objects.filter(
        term_result=term_result,
        teacher=teacher
    ).first()

    # Get student results for display
    results = StudentResult.objects.filter(
        student=student,
        term=term,
        result_template=result_template
    ).select_related('class_subject__subject').order_by('class_subject__order')

    from .forms import ReportCardCommentForm

    if request.method == 'POST':
        form = ReportCardCommentForm(request.POST, instance=report_comment)
        score_errors = []
        saved_subjects = []
        results_updated = False

        for result in results:
            test_score_raw = request.POST.get(f'test_{result.id}', '').strip()
            exam_score_raw = request.POST.get(f'exam_{result.id}', '').strip()
            result_changed = False

            if test_score_raw != '':
                try:
                    test_score = float(test_score_raw)
                except ValueError:
                    score_errors.append(f'Invalid test score for {result.class_subject.subject.name}.')
                else:
                    if test_score < 0 or test_score > result.result_template.test_max_score:
                        score_errors.append(
                            f'Test score for {result.class_subject.subject.name} must be between 0 and {result.result_template.test_max_score}.'
                        )
                    else:
                        result.test_score = test_score
                        result_changed = True

            if exam_score_raw != '':
                try:
                    exam_score = float(exam_score_raw)
                except ValueError:
                    score_errors.append(f'Invalid exam score for {result.class_subject.subject.name}.')
                else:
                    if exam_score < 0 or exam_score > result.result_template.exam_max_score:
                        score_errors.append(
                            f'Exam score for {result.class_subject.subject.name} must be between 0 and {result.result_template.exam_max_score}.'
                        )
                    else:
                        result.exam_score = exam_score
                        result_changed = True

            if result_changed:
                result.entered_by = request.user
                result.save()
                saved_subjects.append(result.class_subject.subject.name)
                results_updated = True

        if score_errors:
            for error in score_errors:
                messages.error(request, error)

        if form.is_valid():
            comment = form.save(commit=False)
            comment.term_result = term_result
            comment.teacher = teacher
            comment.created_by = request.user
            if comment.comment or report_comment:
                comment.save()
        else:
            messages.error(request, 'Please correct the comment form errors below.')

        if results_updated and not score_errors:
            TermResult.objects.filter(
                student=student,
                term=term,
                result_template=result_template
            ).update(is_complete=False, completed_at=None)
            if saved_subjects:
                subject_list = ', '.join(saved_subjects)
                messages.success(request, f'Saved scores for: {subject_list}.')
            else:
                messages.success(request, 'Report card updated successfully.')
            return redirect('teacher_class_results', class_id=student.student_class.id, term_id=term.id)

        if not results_updated and (not form.is_valid() or not form.cleaned_data.get('comment', '').strip()):
            messages.info(request, 'No changes detected to save.')
    else:
        form = ReportCardCommentForm(instance=report_comment)

    # Get student conduct data
    student_conduct = StudentConduct.objects.filter(
        student=student,
        term=term
    ).first()

    context = {
        'student': student,
        'term': term,
        'term_result': term_result,
        'results': results,
        'form': form,
        'comment': report_comment,
        'student_conduct': student_conduct,
    }

    return render(request, 'teachers/results/edit_report_card.html', context)


@login_required
def teacher_view_report_card_comments(request, student_id, term_id):
    """Teachers view all comments on a student's report card"""
    try:
        teacher = request.user.teacher_profile
    except:
        messages.error(request, 'You must be a teacher to access this page.')
        return redirect('home')

    student = get_object_or_404(Student, pk=student_id)
    term = get_object_or_404(Term, pk=term_id)

    # Verify teacher is assigned to student's class
    from school_classes.models import ClassTeacher
    if not ClassTeacher.objects.filter(teacher=teacher, school_class=student.student_class).exists():
        messages.error(request, 'You are not authorized to view this report card.')
        return redirect('home')

    # Get result template
    try:
        result_template = ResultTemplate.objects.get(
            school_class=student.student_class,
            term=term,
            is_active=True
        )
    except ResultTemplate.DoesNotExist:
        messages.error(request, 'No results available for this term.')
        return redirect('home')

    # Get term result and comments
    term_result, created = TermResult.objects.get_or_create(
        student=student,
        term=term,
        result_template=result_template,
        defaults={'is_complete': False}
    )

    comments = ReportCardComment.objects.filter(term_result=term_result)

    context = {
        'student': student,
        'term': term,
        'term_result': term_result,
        'comments': comments,
    }

    return render(request, 'teachers/results/report_card_comments.html', context)


# ==================== ADMIN: RESULT PUBLICATION ====================

def admin_is_staff(user):
    """Check if user is admin/staff"""
    try:
        return user.is_superuser or user_is_tenant_admin(user)
    except:
        return False


@login_required
def publish_result(request, result_id):
    """Admin publishes a single result so student can see it"""
    if not admin_is_staff(request.user):
        messages.error(request, 'You do not have permission to publish results.')
        return redirect('home')
    
    result = get_object_or_404(StudentResult, pk=result_id)
    result.is_published = True
    from django.utils import timezone
    result.published_at = timezone.now()
    result.published_by = request.user
    result.save()
    
    messages.success(request, f'Result for {result.student.full_name()} - {result.class_subject.subject.name} published.')
    return redirect('results_home')


@login_required
def unpublish_result(request, result_id):
    """Admin unpublishes a result so student cannot see it"""
    if not admin_is_staff(request.user):
        messages.error(request, 'You do not have permission to unpublish results.')
        return redirect('home')
    
    result = get_object_or_404(StudentResult, pk=result_id)
    result.is_published = False
    result.published_at = None
    result.published_by = None
    result.save()
    
    messages.success(request, f'Result for {result.student.full_name()} - {result.class_subject.subject.name} unpublished.')
    return redirect('results_home')


@login_required
def publish_class_results(request, class_id, term_id):
    """Admin publishes all results for a class and term"""
    if not admin_is_staff(request.user):
        messages.error(request, 'You do not have permission to publish results.')
        return redirect('home')
    
    school_class = get_object_or_404(SchoolClasses, pk=class_id)
    term = get_object_or_404(Term, pk=term_id)
    
    # Get all unpublished results for this class and term
    results = StudentResult.objects.filter(
        student__student_class=school_class,
        term=term,
        is_published=False
    )
    
    count = results.count()
    
    if request.method == 'POST':
        from django.utils import timezone
        results.update(
            is_published=True,
            published_at=timezone.now(),
            published_by=request.user
        )
        messages.success(request, f'Published {count} results for {school_class} - {term}.')
        return redirect('results_home')
    
    context = {
        'school_class': school_class,
        'term': term,
        'result_count': count,
    }
    
    return render(request, 'results/admin/confirm_publish_results.html', context)


@login_required
def unpublish_class_results(request, class_id, term_id):
    """Admin unpublishes all results for a class and term"""
    if not admin_is_staff(request.user):
        messages.error(request, 'You do not have permission to unpublish results.')
        return redirect('home')
    
    school_class = get_object_or_404(SchoolClasses, pk=class_id)
    term = get_object_or_404(Term, pk=term_id)
    
    # Get all published results for this class and term
    results = StudentResult.objects.filter(
        student__student_class=school_class,
        term=term,
        is_published=True
    )
    
    count = results.count()
    
    if request.method == 'POST':
        results.update(
            is_published=False,
            published_at=None,
            published_by=None
        )
        messages.success(request, f'Unpublished {count} results for {school_class} - {term}.')
        return redirect('results_home')
    
    context = {
        'school_class': school_class,
        'term': term,
        'result_count': count,
    }
    
    return render(request, 'results/admin/confirm_unpublish_results.html', context)

