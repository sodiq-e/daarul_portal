from collections import defaultdict
from datetime import timedelta

from django.utils.dateparse import parse_date

from exams.models import Term
from .models import AttendanceHoliday, AttendanceRecord, AttendanceSession, AttendanceSettings


def get_active_attendance_sessions():
    settings = AttendanceSettings.objects.filter(pk=1).first()
    uses_morning = settings.school_has_morning_session if settings else True
    uses_afternoon = settings.school_has_afternoon_session if settings else True
    return uses_morning, uses_afternoon


def get_counted_school_days(school_class, start_date, end_date):
    """Return class dates with attendance that should count as school-open days."""
    if not school_class or not start_date or not end_date or start_date > end_date:
        return []

    records_by_date = defaultdict(lambda: {'count': 0, 'any_present': False})
    attendance_records = AttendanceRecord.objects.filter(
        school_class=school_class,
        date__range=(start_date, end_date),
    ).values('date', 'morning_present', 'afternoon_present')

    uses_morning, uses_afternoon = get_active_attendance_sessions()

    for record in attendance_records:
        day_data = records_by_date[record['date']]
        day_data['count'] += 1
        day_data['any_present'] = day_data['any_present'] or (
            (uses_morning and record['morning_present'])
            or (uses_afternoon and record['afternoon_present'])
        )

    sessions_by_date = {
        session['date']: session
        for session in AttendanceSession.objects.filter(
            school_class=school_class,
            date__range=(start_date, end_date),
        ).values('date', 'day_type', 'total_students')
    }

    holidays = AttendanceHoliday.objects.filter(
        is_active=True,
        start_date__lte=end_date,
        end_date__gte=start_date,
    ).values_list('start_date', 'end_date')
    holiday_dates = set()
    for holiday_start, holiday_end in holidays:
        day = max(holiday_start, start_date)
        holiday_end = min(holiday_end, end_date)
        while day <= holiday_end:
            holiday_dates.add(day)
            day += timedelta(days=1)

    counted_dates = []
    for attendance_date, day_data in records_by_date.items():
        if attendance_date in holiday_dates:
            continue

        session = sessions_by_date.get(attendance_date)
        if session and session['day_type'] != 'school_day':
            continue
        if not day_data['count']:
            continue

        expected_students = session['total_students'] if session else 0
        all_students_marked_absent = (
            expected_students > 0
            and day_data['count'] >= expected_students
            and not day_data['any_present']
        )
        if not all_students_marked_absent:
            counted_dates.append(attendance_date)

    return sorted(counted_dates)


def get_report_card_attendance(student, school_class, start_date, end_date, student_conduct=None):
    """Calculate report-card attendance using the school's active sessions."""
    uses_morning, uses_afternoon = get_active_attendance_sessions()
    sessions_per_day = int(uses_morning) + int(uses_afternoon)
    counted_days = get_counted_school_days(school_class, start_date, end_date)
    records = AttendanceRecord.objects.filter(
        student=student,
        school_class=school_class,
        date__in=counted_days,
    )
    days_marked = records.values('date').distinct().count()
    total_sessions = len(counted_days) * sessions_per_day
    attended_sessions = sum(
        int(uses_morning and record.morning_present)
        + int(uses_afternoon and record.afternoon_present)
        for record in records
    )
    attendance_percentage = round(attended_sessions / total_sessions * 100, 2) if total_sessions else None

    manual_percentage = (
        student_conduct.manual_attendance_percentage
        if student_conduct else None
    )
    if manual_percentage is not None and days_marked == 0:
        manual_days = student_conduct.manual_attendance_days_marked
        manual_total = student_conduct.manual_attendance_total_sessions
        if manual_total is not None:
            total_sessions = manual_total
        elif manual_days is not None:
            total_sessions = manual_days * sessions_per_day

        manual_attended = student_conduct.manual_attendance_sessions_attended
        if manual_attended is not None:
            attended_sessions = manual_attended
        elif total_sessions:
            attended_sessions = round(float(manual_percentage) * total_sessions / 100)

        attendance_percentage = float(manual_percentage)

    return {
        'records': records,
        'days_marked': days_marked,
        'sessions_opened': total_sessions,
        'sessions_attended': attended_sessions,
        'sessions_absent': max(total_sessions - attended_sessions, 0),
        'percentage': attendance_percentage,
        'has_attendance': bool(
            total_sessions
            or days_marked
            or manual_percentage is not None
            or attendance_percentage is not None
        ),
    }


def get_attendance_report_filter(request):
    """Resolve a term-first period filter, with dates only narrowing the term."""
    terms = Term.objects.for_request(request).order_by('-academic_year', 'name')
    raw_term_id = request.GET.get('term_id', '').strip()
    selected_term = None
    filter_error = ''
    if raw_term_id:
        try:
            selected_term = terms.filter(pk=int(raw_term_id)).first()
        except (TypeError, ValueError):
            selected_term = None
        if selected_term is None:
            filter_error = 'The selected term is not available.'

    raw_start_date = request.GET.get('start_date', '').strip()
    raw_end_date = request.GET.get('end_date', '').strip()
    selected_start = parse_date(raw_start_date) if raw_start_date else None
    selected_end = parse_date(raw_end_date) if raw_end_date else None
    if raw_start_date and selected_start is None:
        filter_error = 'Enter a valid start date.'
    if raw_end_date and selected_end is None:
        filter_error = 'Enter a valid end date.'

    period_start = selected_start
    period_end = selected_end
    displayed_start = raw_start_date if selected_start else ''
    displayed_end = raw_end_date if selected_end else ''
    if selected_term:
        if not selected_term.start_date or not selected_term.end_date:
            filter_error = 'Configure start and end dates for the selected term before generating this report.'
            period_start = period_end = None
        else:
            period_start = max(selected_term.start_date, selected_start or selected_term.start_date)
            period_end = min(selected_term.end_date, selected_end or selected_term.end_date)

    if period_start and period_end and period_start > period_end and not filter_error:
        filter_error = 'The date range does not overlap the selected term.'

    return {
        'terms': terms,
        'selected_term': selected_term,
        'selected_term_id': str(selected_term.pk) if selected_term else '',
        'start_date': displayed_start,
        'end_date': displayed_end,
        'period_start': period_start,
        'period_end': period_end,
        'period_filter_error': filter_error,
    }


def filter_attendance_records_by_period(records, period_filter):
    if period_filter['period_filter_error']:
        return records.none()
    if period_filter['period_start']:
        records = records.filter(date__gte=period_filter['period_start'])
    if period_filter['period_end']:
        records = records.filter(date__lte=period_filter['period_end'])
    return records
