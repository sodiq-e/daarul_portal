from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import RequestFactory, TestCase

from exams.models import Subject, Term
from settingsapp.models import Tenant
from settingsapp.tenant_utils import clear_current_tenant, set_current_tenant
from school_classes.models import ClassTeacher, SchoolClasses, Teacher, TeacherPermission
from students.models import Student

from .forms import AttendanceHolidayForm, AttendanceSettingsForm
from .models import AttendanceHoliday, AttendanceRecord, AttendanceSession, AttendanceSettings
from .services import (
    filter_attendance_records_by_period,
    get_attendance_report_filter,
    get_counted_school_days,
    get_report_card_attendance,
)


class AttendanceDateSettingsTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(
            name='Attendance Settings School',
            slug='attendance-settings-school',
            hostname='attendance-settings.example.com',
        )
        set_current_tenant(self.tenant)
        self.admin = get_user_model().objects.create_superuser(
            username='attendance-settings-admin',
            password='secret123',
            email='attendance-settings-admin@example.com',
        )
        self.admin.profile.is_approved = True
        self.admin.profile.save()
        self.admin.groups.add(Group.objects.create(name='Staff'))
        self.client.force_login(self.admin)

    def tearDown(self):
        clear_current_tenant()

    def test_session_dates_must_be_entered_as_a_valid_pair(self):
        data = {
            'enable_term_date_restriction': 'on',
            'school_session_start_date': '2026-09-01',
            'school_session_close_date': '',
            'allow_retroactive_marking': 'on',
            'minimum_attendance_percentage': '75',
            'attendance_calculation_method': 'sessions',
            'school_has_morning_session': 'on',
            'school_has_afternoon_session': 'on',
            'morning_session_start': '08:00',
            'morning_session_end': '12:00',
            'afternoon_session_start': '13:00',
            'afternoon_session_end': '15:00',
        }
        form = AttendanceSettingsForm(data=data, instance=AttendanceSettings())

        self.assertFalse(form.is_valid())
        self.assertIn(
            'Enter both school session dates, or leave both blank.',
            form.non_field_errors(),
        )

    def test_holiday_dates_must_be_in_chronological_order(self):
        form = AttendanceHolidayForm(data={
            'name': 'Mid-term break',
            'holiday_type': 'midterm_break',
            'start_date': '2026-10-10',
            'end_date': '2026-10-09',
            'description': '',
            'is_active': 'on',
        })

        self.assertFalse(form.is_valid())
        self.assertIn(
            'Holiday end date must be on or after its start date.',
            form.non_field_errors(),
        )

    def test_general_settings_page_saves_school_session_dates(self):
        response = self.client.post('/attendance/settings/', {
            'enable_term_date_restriction': 'on',
            'school_session_start_date': '2026-09-01',
            'school_session_close_date': '2027-07-31',
            'allow_retroactive_marking': 'on',
            'minimum_attendance_percentage': '75',
            'attendance_calculation_method': 'sessions',
            'school_has_morning_session': 'on',
            'school_has_afternoon_session': 'on',
            'morning_session_start': '08:00',
            'morning_session_end': '12:00',
            'afternoon_session_start': '13:00',
            'afternoon_session_end': '15:00',
        })

        self.assertEqual(response.status_code, 302)
        settings = AttendanceSettings.objects.get(pk=1)
        self.assertEqual(settings.school_session_start_date, date(2026, 9, 1))
        self.assertEqual(settings.school_session_close_date, date(2027, 7, 31))

    def test_general_settings_page_renders_session_terms_and_holidays(self):
        response = self.client.get('/attendance/settings/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'School session starts')
        self.assertContains(response, 'School term dates')
        self.assertContains(response, 'School holidays and breaks')

    def test_general_settings_page_can_add_holidays(self):
        response = self.client.post('/attendance/settings/', {
            'save_holidays': '1',
            'holidays-TOTAL_FORMS': '1',
            'holidays-INITIAL_FORMS': '0',
            'holidays-MIN_NUM_FORMS': '0',
            'holidays-MAX_NUM_FORMS': '1000',
            'holidays-0-name': 'Mid-term break',
            'holidays-0-holiday_type': 'midterm_break',
            'holidays-0-start_date': '2026-10-12',
            'holidays-0-end_date': '2026-10-16',
            'holidays-0-description': '',
            'holidays-0-is_active': 'on',
        })

        self.assertEqual(response.status_code, 302)
        holiday = AttendanceHoliday.objects.get(name='Mid-term break')
        self.assertEqual(holiday.start_date, date(2026, 10, 12))
        self.assertEqual(holiday.end_date, date(2026, 10, 16))

    def test_general_settings_page_persists_term_date_formset(self):
        term = Term.objects.create(
            name='first',
            display_name='First Term',
            academic_year='2026/2027',
        )

        response = self.client.post('/attendance/settings/', {
            'save_term_dates': '1',
            'terms-TOTAL_FORMS': '1',
            'terms-INITIAL_FORMS': '1',
            'terms-MIN_NUM_FORMS': '0',
            'terms-MAX_NUM_FORMS': '1000',
            'terms-0-id': str(term.pk),
            'terms-0-start_date': '2026-09-01',
            'terms-0-end_date': '2026-12-15',
            'terms-0-next_term_begins_date': '2027-01-05',
        })

        self.assertEqual(response.status_code, 302)
        term.refresh_from_db()
        self.assertEqual(term.start_date, date(2026, 9, 1))
        self.assertEqual(term.end_date, date(2026, 12, 15))
        self.assertEqual(term.next_term_begins_date, date(2027, 1, 5))

    def test_admin_attendance_report_renders_term_as_primary_filter(self):
        term = Term.objects.create(
            name='first',
            display_name='First Term',
            academic_year='2026/2027',
            start_date=date(2026, 9, 1),
            end_date=date(2026, 12, 15),
        )

        response = self.client.get(
            '/attendance/admin/student-settings/',
            {'term_id': term.pk, 'start_date': '2026-09-10'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Academic Term (primary filter)')
        self.assertContains(response, 'First Term (2026/2027)')
        self.assertContains(response, 'Date fields can only narrow this term.')

    def test_class_attendance_report_filters_by_term_and_shows_session_totals(self):
        school_class = SchoolClasses.objects.create(class_name='Basic 2')
        term = Term.objects.create(
            name='first',
            display_name='First Term',
            academic_year='2026/2027',
            start_date=date(2026, 9, 1),
            end_date=date(2026, 12, 15),
        )
        student = Student.objects.create(
            admission_no='ATT-REPORT-001',
            surname='Report',
            other_names='Student',
            student_class=school_class,
            status='active',
        )
        AttendanceRecord.objects.create(
            student=student,
            school_class=school_class,
            date=date(2026, 9, 10),
            morning_present=True,
            afternoon_present=False,
        )
        AttendanceRecord.objects.create(
            student=student,
            school_class=school_class,
            date=date(2026, 12, 20),
            morning_present=True,
            afternoon_present=True,
        )

        response = self.client.get(
            '/attendance/report/',
            {'class_id': school_class.pk, 'term_id': term.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Primary period: <strong>First Term (2026/2027)</strong>')
        self.assertContains(response, 'Available Sessions')
        self.assertContains(response, 'Sep 10, 2026')
        self.assertNotContains(response, 'Dec 20, 2026')

    def test_teacher_can_mark_attendance_for_a_future_inactive_term(self):
        teacher_user = get_user_model().objects.create_user(
            username='advance-attendance-teacher',
            password='secret123',
        )
        teacher = Teacher.objects.create(
            user=teacher_user,
            employee_id='ADV-ATT-001',
            is_approved=True,
        )
        TeacherPermission.objects.create(
            teacher=teacher,
            permission='mark_attendance',
            is_granted=True,
        )
        school_class = SchoolClasses.objects.create(class_name='Advance Class')
        subject = Subject.objects.create(name='English', code='ADV-ENG')
        ClassTeacher.objects.create(
            teacher=teacher,
            school_class=school_class,
            subject=subject,
        )
        student = Student.objects.create(
            admission_no='ADV-ATT-STU-001',
            surname='Future',
            other_names='Student',
            student_class=school_class,
            status='active',
        )
        future_date = date(2027, 1, 12)
        Term.objects.create(
            name='second',
            display_name='Second Term',
            academic_year='2026/2027',
            start_date=date(2027, 1, 5),
            end_date=date(2027, 4, 10),
            is_active=False,
        )
        AttendanceSettings.objects.create(
            pk=1,
            school_session_start_date=date(2026, 9, 1),
            school_session_close_date=date(2027, 7, 31),
        )
        self.client.force_login(teacher_user)

        page = self.client.get('/attendance/teacher/mark/', {
            'class_id': school_class.pk,
            'date': future_date.isoformat(),
        })

        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.context['date_allowed'])
        self.assertContains(page, 'Choose a future date to prepare attendance in advance.')

        response = self.client.post('/attendance/teacher/mark/', {
            'class_id': school_class.pk,
            'date': future_date.isoformat(),
            'day_type': 'school_day',
            f'student_{student.pk}_morning': 'on',
            f'student_{student.pk}_afternoon': 'on',
        })

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            AttendanceRecord.objects.filter(
                student=student,
                school_class=school_class,
                date=future_date,
                morning_present=True,
                afternoon_present=True,
            ).exists()
        )


class CountedAttendanceDayTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(
            name='Attendance Day School',
            slug='attendance-day-school',
            hostname='attendance-day.example.com',
        )
        set_current_tenant(self.tenant)
        self.school_class = SchoolClasses.objects.create(class_name='Basic 1')
        self.students = [
            Student.objects.create(
                admission_no='ATT-DAY-%s' % index,
                surname='Student',
                other_names=str(index),
                student_class=self.school_class,
                status='active',
            )
            for index in range(3)
        ]
        AttendanceSettings.objects.create(
            pk=1,
            school_has_morning_session=True,
            school_has_afternoon_session=True,
        )

    def tearDown(self):
        clear_current_tenant()

    def add_session(self, attendance_date, day_type='school_day'):
        AttendanceSession.objects.create(
            school_class=self.school_class,
            date=attendance_date,
            total_students=len(self.students),
            day_type=day_type,
        )

    def add_record(self, student, attendance_date, morning=False, afternoon=False):
        AttendanceRecord.objects.create(
            student=student,
            school_class=self.school_class,
            date=attendance_date,
            morning_present=morning,
            afternoon_present=afternoon,
        )

    def test_open_days_exclude_unmarked_fully_absent_and_holiday_dates(self):
        unmarked_date = date(2026, 9, 1)
        all_absent_date = date(2026, 9, 2)
        attended_date = date(2026, 9, 3)
        holiday_date = date(2026, 9, 4)
        incomplete_absence_date = date(2026, 9, 5)

        self.add_session(unmarked_date)
        self.add_session(all_absent_date)
        for student in self.students:
            self.add_record(student, all_absent_date)

        self.add_session(attended_date)
        self.add_record(self.students[0], attended_date, morning=True, afternoon=True)

        self.add_session(holiday_date)
        self.add_record(self.students[0], holiday_date, morning=True, afternoon=True)
        AttendanceHoliday.objects.create(
            name='School holiday',
            holiday_type='public_holiday',
            start_date=holiday_date,
            end_date=holiday_date,
            is_active=True,
        )

        self.add_session(incomplete_absence_date)
        for student in self.students[:2]:
            self.add_record(student, incomplete_absence_date)

        self.assertEqual(
            get_counted_school_days(
                self.school_class,
                unmarked_date,
                incomplete_absence_date,
            ),
            [attended_date, incomplete_absence_date],
        )

    def test_non_school_attendance_session_is_not_counted(self):
        holiday_date = date(2026, 9, 6)
        self.add_session(holiday_date, day_type='public_holiday')
        self.add_record(self.students[0], holiday_date, morning=True, afternoon=True)

        self.assertEqual(
            get_counted_school_days(self.school_class, holiday_date, holiday_date),
            [],
        )

    def test_report_card_counts_enabled_morning_and_afternoon_sessions(self):
        all_absent_date = date(2026, 9, 6)
        attendance_date = date(2026, 9, 7)
        self.add_session(all_absent_date)
        for student in self.students:
            self.add_record(student, all_absent_date)
        self.add_session(attendance_date)
        self.add_record(self.students[0], attendance_date, morning=True, afternoon=False)

        summary = get_report_card_attendance(
            self.students[0],
            self.school_class,
            all_absent_date,
            attendance_date,
        )

        self.assertEqual(summary['sessions_opened'], 2)
        self.assertEqual(summary['sessions_attended'], 1)
        self.assertEqual(summary['sessions_absent'], 1)
        self.assertEqual(summary['percentage'], 50)

        settings = AttendanceSettings.objects.get(pk=1)
        settings.school_has_afternoon_session = False
        settings.save()
        summary = get_report_card_attendance(
            self.students[0],
            self.school_class,
            attendance_date,
            attendance_date,
        )

        self.assertEqual(summary['sessions_opened'], 1)
        self.assertEqual(summary['sessions_attended'], 1)
        self.assertEqual(summary['sessions_absent'], 0)
        self.assertEqual(summary['percentage'], 100)

    def test_selected_term_bounds_dates_and_date_filter_only_narrows_term(self):
        term = Term.objects.create(
            name='first',
            display_name='First Term',
            academic_year='2026/2027',
            start_date=date(2026, 9, 1),
            end_date=date(2026, 12, 15),
        )
        for attendance_date in (
            date(2026, 8, 31),
            date(2026, 9, 15),
            date(2026, 10, 2),
        ):
            self.add_record(self.students[0], attendance_date, morning=True, afternoon=True)
        request = RequestFactory().get(
            '/attendance/report/',
            {
                'term_id': str(term.pk),
                'start_date': '2026-08-15',
                'end_date': '2026-10-01',
            },
        )

        period_filter = get_attendance_report_filter(request)
        matching_records = filter_attendance_records_by_period(
            AttendanceRecord.objects.all(),
            period_filter,
        )

        self.assertEqual(period_filter['selected_term'], term)
        self.assertEqual(period_filter['period_start'], date(2026, 9, 1))
        self.assertEqual(period_filter['period_end'], date(2026, 10, 1))
        self.assertEqual(
            list(matching_records.values_list('date', flat=True)),
            [date(2026, 9, 15)],
        )
