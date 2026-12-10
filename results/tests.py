from datetime import date
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.db.models import Avg
from django.test import Client, RequestFactory, TestCase
from unittest.mock import patch

from attendance.models import AttendanceRecord, AttendanceSession
from exams.models import ClassSubject, Subject, Term
from school_classes.models import ClassTeacher, SchoolClasses, Teacher
from settingsapp.models import Tenant
from settingsapp.tenant_utils import clear_current_tenant, set_current_tenant
from students.models import Student

from .models import GradeScale, Promotion, ResultTemplate, StudentResult, WeeklyAssessmentRecord
from .views import build_weekly_assessment_chart_data, promotions_list


class PromotionWorkflowTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(
            name='Promotion School',
            slug='promotion-school',
            hostname='promotion-school.example.com',
        )
        set_current_tenant(self.tenant)
        self.user = get_user_model().objects.create_superuser(
            username='promotion-admin',
            password='secret123',
            email='admin@example.com',
        )
        self.source_class = SchoolClasses.objects.create(class_name='Basic 1')
        self.target_class = SchoolClasses.objects.create(class_name='Basic 2')
        self.term = Term.objects.create(
            name='first',
            display_name='First Term',
            academic_year='2026/2027',
            is_active=True,
        )
        self.student = Student.objects.create(
            admission_no='PROMO001',
            surname='Test',
            other_names='Student',
            student_class=self.source_class,
            status='active',
        )
        self.factory = RequestFactory()

    def tearDown(self):
        clear_current_tenant()

    def test_bulk_promotion_updates_student_class(self):
        request = self.factory.post('/results/promotions/', {
            'source_class': str(self.source_class.pk),
            'target_class': str(self.target_class.pk),
            'term': str(self.term.pk),
            'student_ids': [str(self.student.pk)],
            'remarks': 'Promoted after successful term.',
        })
        request.user = self.user
        request.session = self.client.session
        setattr(request, '_messages', FallbackStorage(request))

        response = promotions_list(request)

        self.assertEqual(response.status_code, 302)
        self.student.refresh_from_db()
        self.assertEqual(self.student.student_class_id, self.target_class.id)
        self.assertTrue(Promotion.objects.filter(
            student=self.student,
            from_class=self.source_class,
            to_class=self.target_class,
            term=self.term,
        ).exists())

    def test_selected_student_without_target_class_moves_to_next_class(self):
        request = self.factory.post('/results/promotions/', {
            'source_class': '',
            'target_class': '',
            'term': str(self.term.pk),
            'student_ids': [str(self.student.pk)],
            'remarks': 'Automatic next-class promotion.',
        })
        request.user = self.user
        request.session = self.client.session
        setattr(request, '_messages', FallbackStorage(request))

        response = promotions_list(request)

        self.assertEqual(response.status_code, 302)
        self.student.refresh_from_db()
        self.assertEqual(self.student.student_class_id, self.target_class.id)
        self.assertTrue(Promotion.objects.filter(
            student=self.student,
            from_class=self.source_class,
            to_class=self.target_class,
            term=self.term,
        ).exists())


class WeeklyAssessmentModelTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(
            name='Weekly Assessment School',
            slug='weekly-assessment-school',
            hostname='weekly-assessment.example.com',
        )
        set_current_tenant(self.tenant)
        self.school_class = SchoolClasses.objects.create(class_name='Basic 3')
        self.term = Term.objects.create(
            name='first',
            display_name='First Term',
            academic_year='2026/2027',
            is_active=True,
        )
        self.subject = Subject.objects.create(
            name='Mathematics',
            code='MATH',
            tenant=self.tenant,
        )
        from exams.models import ClassSubject
        self.class_subject = ClassSubject.objects.create(
            school_class=self.school_class,
            subject=self.subject,
            tenant=self.tenant,
        )
        self.student = Student.objects.create(
            admission_no='WEEK001',
            surname='Doe',
            other_names='Jane',
            student_class=self.school_class,
            status='active',
        )

    def tearDown(self):
        clear_current_tenant()

    def test_weekly_assessment_percentage_and_aggregate_are_calculated(self):
        assessment = WeeklyAssessmentRecord.objects.create(
            student=self.student,
            class_subject=self.class_subject,
            term=self.term,
            academic_year='2026/2027',
            week_number=1,
            assessment_date='2026-09-05',
            score=18,
            out_of=20,
        )

        self.assertEqual(assessment.percentage, 90.00)
        self.assertEqual(assessment.total_score, 18)
        self.assertEqual(assessment.average_score, 18.00)

        second_assessment = WeeklyAssessmentRecord.objects.create(
            student=self.student,
            class_subject=self.class_subject,
            term=self.term,
            academic_year='2026/2027',
            week_number=2,
            assessment_date='2026-09-12',
            score=16,
            out_of=20,
        )

        queryset = WeeklyAssessmentRecord.objects.filter(student=self.student, term=self.term)
        average = queryset.aggregate(avg_score=Avg('score'))['avg_score']
        self.assertEqual(float(average), 17.0)
        self.assertEqual(second_assessment.percentage, 80.00)


class WeeklyAssessmentBulkEntryTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(
            name='Bulk Weekly Assessment School',
            slug='bulk-weekly-assessment-school',
            hostname='bulk-weekly-assessment.example.com',
        )
        set_current_tenant(self.tenant)
        self.school_class = SchoolClasses.objects.create(class_name='Basic 4')
        self.term = Term.objects.create(
            name='first',
            display_name='First Term',
            academic_year='2026/2027',
            is_active=True,
        )
        self.subject = Subject.objects.create(
            name='English',
            code='ENG',
            tenant=self.tenant,
        )
        from exams.models import ClassSubject
        self.class_subject = ClassSubject.objects.create(
            school_class=self.school_class,
            subject=self.subject,
            tenant=self.tenant,
        )
        self.student = Student.objects.create(
            admission_no='WEEK002',
            surname='Smith',
            other_names='Alice',
            student_class=self.school_class,
            status='active',
        )
        self.user = get_user_model().objects.create_user(
            username='bulk-teacher',
            email='teacher@example.com',
            password='secret123',
        )
        self.teacher = Teacher.objects.create(
            user=self.user,
            employee_id='T-100',
            is_approved=True,
            tenant=self.tenant,
        )
        ClassTeacher.objects.create(
            tenant=self.tenant,
            teacher=self.teacher,
            school_class=self.school_class,
            subject=self.subject,
            is_active=True,
        )
        self.factory = RequestFactory()

    def test_bulk_weekly_assessment_entry_saves_scores(self):
        request = self.factory.post(
            f'/results/weekly-assessment/bulk-entry/{self.school_class.pk}/{self.term.pk}/',
            {
                'week_number': '3',
                'assessment_date': '2026-09-15',
                f'score_{self.student.pk}_{self.class_subject.pk}': '18',
                f'out_of_{self.student.pk}_{self.class_subject.pk}': '20',
                f'assessment_type_{self.student.pk}_{self.class_subject.pk}': 'quiz',
                f'remarks_{self.student.pk}_{self.class_subject.pk}': 'Very good progress',
            }
        )
        request.user = self.user
        request.session = self.client.session
        setattr(request, '_messages', FallbackStorage(request))

        from .views import bulk_weekly_assessment_entry
        response = bulk_weekly_assessment_entry(request, self.school_class.pk, self.term.pk)

        self.assertEqual(response.status_code, 302)
        record = WeeklyAssessmentRecord.objects.get(
            student=self.student,
            class_subject=self.class_subject,
            term=self.term,
            week_number=3,
        )
        self.assertEqual(float(record.score), 18)
        self.assertEqual(float(record.out_of), 20)
        self.assertEqual(record.assessment_type, 'quiz')
        self.assertEqual(record.remarks, 'Very good progress')

    def test_bulk_weekly_assessment_entry_updates_out_of_without_score(self):
        record = WeeklyAssessmentRecord.objects.create(
            student=self.student,
            class_subject=self.class_subject,
            term=self.term,
            academic_year=self.term.academic_year,
            week_number=3,
            assessment_date='2026-09-15',
            assessment_type='classwork',
            score=12,
            out_of=15,
            remarks='Old comment',
            created_by=self.user,
        )

        request = self.factory.post(
            f'/results/weekly-assessment/bulk-entry/{self.school_class.pk}/{self.term.pk}/',
            {
                'week_number': '3',
                'assessment_date': '2026-09-15',
                f'score_{self.student.pk}_{self.class_subject.pk}': '12',
                f'out_of_{self.student.pk}_{self.class_subject.pk}': '25',
                f'assessment_type_{self.student.pk}_{self.class_subject.pk}': 'quiz',
                f'remarks_{self.student.pk}_{self.class_subject.pk}': 'Updated remark',
            }
        )
        request.user = self.user
        request.session = self.client.session
        setattr(request, '_messages', FallbackStorage(request))

        from .views import bulk_weekly_assessment_entry
        response = bulk_weekly_assessment_entry(request, self.school_class.pk, self.term.pk)

        self.assertEqual(response.status_code, 302)
        record.refresh_from_db()
        self.assertEqual(float(record.out_of), 25)
        self.assertEqual(record.assessment_type, 'quiz')
        self.assertEqual(record.remarks, 'Updated remark')


class WeeklyAssessmentChartFilterTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(
            name='Chart Weekly Assessment School',
            slug='chart-weekly-assessment-school',
            hostname='chart-weekly-assessment.example.com',
        )
        set_current_tenant(self.tenant)
        self.school_class = SchoolClasses.objects.create(class_name='Basic 5')
        self.term = Term.objects.create(
            name='first',
            display_name='First Term',
            academic_year='2026/2027',
            is_active=True,
        )
        self.subject_math = Subject.objects.create(
            name='Mathematics',
            code='MATH',
            tenant=self.tenant,
        )
        self.subject_english = Subject.objects.create(
            name='English',
            code='ENG',
            tenant=self.tenant,
        )
        from exams.models import ClassSubject
        self.math_class_subject = ClassSubject.objects.create(
            school_class=self.school_class,
            subject=self.subject_math,
            tenant=self.tenant,
        )
        self.english_class_subject = ClassSubject.objects.create(
            school_class=self.school_class,
            subject=self.subject_english,
            tenant=self.tenant,
        )
        self.student = Student.objects.create(
            admission_no='WEEK003',
            surname='Brown',
            other_names='Chris',
            student_class=self.school_class,
            status='active',
        )
        WeeklyAssessmentRecord.objects.create(
            student=self.student,
            class_subject=self.math_class_subject,
            term=self.term,
            academic_year='2026/2027',
            week_number=1,
            assessment_date='2026-09-05',
            score=80,
            out_of=100,
        )
        WeeklyAssessmentRecord.objects.create(
            student=self.student,
            class_subject=self.math_class_subject,
            term=self.term,
            academic_year='2026/2027',
            week_number=2,
            assessment_date='2026-09-12',
            score=70,
            out_of=100,
        )
        WeeklyAssessmentRecord.objects.create(
            student=self.student,
            class_subject=self.english_class_subject,
            term=self.term,
            academic_year='2026/2027',
            week_number=1,
            assessment_date='2026-09-05',
            score=90,
            out_of=100,
        )

    def tearDown(self):
        clear_current_tenant()


    def test_chart_uses_week_labels_when_subject_filter_is_applied(self):
        queryset = WeeklyAssessmentRecord.objects.filter(student=self.student)
        labels, data = build_weekly_assessment_chart_data(
            queryset,
            academic_year='2026/2027',
            term_id=str(self.term.id),
            subject_id=str(self.subject_math.id),
            week_from='',
            week_to='',
        )

        self.assertEqual(labels, ['Week 1', 'Week 2'])
        self.assertEqual(data, [80.0, 70.0])

    def test_chart_uses_subject_labels_when_no_subject_filter_is_active(self):
        queryset = WeeklyAssessmentRecord.objects.filter(student=self.student)
        labels, data = build_weekly_assessment_chart_data(
            queryset,
            academic_year='2026/2027',
            term_id=str(self.term.id),
            subject_id='',
            week_from='',
            week_to='',
        )

        self.assertEqual(labels, ['English', 'Mathematics'])
        self.assertEqual(data, [90.0, 75.0])

    def tearDown(self):
        clear_current_tenant()


class StudentResultsLookupTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(
            name='Student Results Lookup School',
            slug='student-results-lookup-school',
            hostname='student-results-lookup.example.com',
        )
        set_current_tenant(self.tenant)
        self.school_class = SchoolClasses.objects.create(class_name='Basic 6')
        self.subject = Subject.objects.create(name='Science', code='SCI', tenant=self.tenant)
        self.class_subject = ClassSubject.objects.create(
            school_class=self.school_class,
            subject=self.subject,
            tenant=self.tenant,
        )
        self.grade_scale = GradeScale.objects.create(
            name='Standard',
            min_score=0,
            max_score=100,
            grade='A',
            remark='Excellent',
            grade_point=5,
            tenant=self.tenant,
        )
        self.user = get_user_model().objects.create_user(username='result-student', password='secret123')
        self.user.profile.is_approved = True
        self.user.profile.requested_group = 'Student'
        self.user.profile.save()
        self.student = Student.objects.create(
            admission_no='RESULT001',
            surname='Own',
            other_names='Student',
            student_class=self.school_class,
            user=self.user,
            tenant=self.tenant,
        )
        self.other_student = Student.objects.create(
            admission_no='RESULT002',
            surname='Other',
            other_names='Student',
            student_class=self.school_class,
            tenant=self.tenant,
        )
        self.own_term = Term.objects.create(
            name='first', display_name='First Term', academic_year='2025/2026', tenant=self.tenant,
        )
        self.other_term = Term.objects.create(
            name='second', display_name='Second Term', academic_year='2024/2025', tenant=self.tenant,
        )
        self.own_template = ResultTemplate.objects.create(
            name='Own Results', school_class=self.school_class, term=self.own_term,
            grade_scale=self.grade_scale, tenant=self.tenant,
        )
        self.other_template = ResultTemplate.objects.create(
            name='Other Results', school_class=self.school_class, term=self.other_term,
            grade_scale=self.grade_scale, tenant=self.tenant,
        )
        StudentResult.objects.create(
            student=self.student, class_subject=self.class_subject, term=self.own_term,
            result_template=self.own_template, is_published=True, tenant=self.tenant,
        )
        StudentResult.objects.create(
            student=self.other_student, class_subject=self.class_subject, term=self.other_term,
            result_template=self.other_template, is_published=True, tenant=self.tenant,
        )
        self.client = Client()
        self.client.force_login(self.user)

    def tearDown(self):
        clear_current_tenant()

    def test_student_lookup_ignores_another_admission_number_and_labels_session(self):
        response = self.client.post(
            '/results/lookup/',
            {'admission_no': self.other_student.admission_no},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'href="#main-content"')
        self.assertContains(response, 'Skip to main content')
        self.assertContains(response, 'First Term (2025/2026)')
        self.assertNotContains(response, '2024/2025')
        self.assertContains(response, self.student.full_name())
        self.assertNotContains(response, self.other_student.full_name())
        self.assertNotContains(response, 'name="admission_no"')

        report_card_url = f'/results/student/{self.student.pk}/{self.own_term.pk}/'
        self.assertContains(response, report_card_url)
        report_card_response = self.client.get(report_card_url)
        self.assertEqual(report_card_response.status_code, 200)
        self.assertTemplateUsed(report_card_response, 'results/student_report_card.html')

    def test_student_can_open_own_report_card_from_results_list(self):
        self.user.profile.is_approved = False
        self.user.profile.save()

        with patch('results.views.user_is_staff', return_value=True):
            response = self.client.get(
                f'/results/student/{self.student.pk}/{self.own_term.pk}/'
            )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'results/student_report_card.html')

        other_response = self.client.get(
            f'/results/student/{self.other_student.pk}/{self.own_term.pk}/'
        )
        self.assertEqual(other_response.status_code, 403)
        self.assertTemplateUsed(other_response, 'errors/403.html')
        self.assertContains(other_response, 'Your account is not approved yet.', status_code=403)

    def test_report_card_displays_next_term_resumption_date(self):
        self.own_term.next_term_begins_date = date(2026, 1, 5)
        self.own_term.save()

        response = self.client.get(
            f'/results/student/{self.student.pk}/{self.own_term.pk}/'
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Next Term Resumption:')
        self.assertContains(response, '05/01/2026')

    def test_historical_session_report_card_uses_historical_class_and_attendance(self):
        historical_class = SchoolClasses.objects.create(class_name='Prep 1', tenant=self.tenant)
        current_class = SchoolClasses.objects.create(class_name='Prep 2', tenant=self.tenant)
        historical_student = Student.objects.create(
            admission_no='HIST001',
            surname='Historical',
            other_names='Student',
            student_class=current_class,
            status='active',
            tenant=self.tenant,
        )
        historical_subject = ClassSubject.objects.create(
            school_class=historical_class,
            subject=self.subject,
            tenant=self.tenant,
        )
        self.own_term.start_date = date(2025, 9, 1)
        self.own_term.end_date = date(2025, 9, 2)
        self.own_term.save()
        historical_template = ResultTemplate.objects.create(
            name='Prep 1 Historical Results',
            school_class=historical_class,
            term=self.own_term,
            grade_scale=self.grade_scale,
            test_max_score=Decimal('40.00'),
            exam_max_score=Decimal('60.00'),
            tenant=self.tenant,
        )
        StudentResult.objects.create(
            student=historical_student,
            class_subject=historical_subject,
            term=self.own_term,
            result_template=historical_template,
            test_score=30,
            exam_score=50,
            tenant=self.tenant,
        )
        current_term = Term.objects.create(
            name='first',
            display_name='First Term',
            academic_year='2026/2027',
            tenant=self.tenant,
        )
        current_prep_student = Student.objects.create(
            admission_no='CURRENT001',
            surname='Current',
            other_names='Prep Student',
            student_class=historical_class,
            status='active',
            tenant=self.tenant,
        )
        StudentResult.objects.create(
            student=current_prep_student,
            class_subject=historical_subject,
            term=self.own_term,
            result_template=self.own_template,
            tenant=self.tenant,
        )
        for attendance_date in (date(2025, 9, 1), date(2025, 9, 2)):
            AttendanceSession.objects.create(
                school_class=historical_class,
                date=attendance_date,
                day_type='school_day',
                tenant=self.tenant,
            )
        AttendanceRecord.objects.create(
            student=historical_student,
            school_class=historical_class,
            date=date(2025, 9, 1),
            morning_present=True,
            afternoon_present=True,
            tenant=self.tenant,
        )
        AttendanceRecord.objects.create(
            student=historical_student,
            school_class=historical_class,
            date=date(2025, 9, 2),
            morning_present=False,
            afternoon_present=False,
            tenant=self.tenant,
        )

        admin = get_user_model().objects.create_superuser(
            username='historical-report-admin',
            password='secret123',
            email='historical-admin@example.com',
        )
        admin.profile.is_approved = True
        admin.profile.save()
        self.client.force_login(admin)

        list_response = self.client.get(
            f'/results/class/{historical_class.pk}/{current_term.pk}/students/',
            {'academic_session': '2025/2026'},
        )

        self.assertEqual(list_response.status_code, 200)
        self.assertContains(list_response, historical_student.full_name().upper())
        self.assertContains(list_response, f'/results/student/{historical_student.pk}/{self.own_term.pk}/')
        self.assertNotContains(list_response, f'/results/student/{historical_student.pk}/{current_term.pk}/')
        self.assertNotContains(list_response, current_prep_student.full_name())
        self.assertContains(list_response, 'Prep 1')

        card_response = self.client.get(
            f'/results/student/{historical_student.pk}/{self.own_term.pk}/'
        )

        self.assertEqual(card_response.status_code, 200)
        self.assertEqual(card_response.context['attendance_sessions_opened'], 4)
        self.assertEqual(card_response.context['attendance_sessions_attended'], 2)
        self.assertEqual(card_response.context['attendance_sessions_absent'], 2)
        self.assertEqual(card_response.context['attendance_percentage'], 50)
        self.assertEqual(card_response.context['report_card_class'], historical_class)
        self.assertContains(card_response, 'Session:</strong> 2025/2026')
        self.assertContains(card_response, 'School Opens:</strong> 01/09/2025')
        self.assertContains(card_response, 'School Closes:</strong> 02/09/2025')
        self.assertContains(card_response, 'Sessions School Opened')

    def test_admin_broadsheet_filters_session_scores_and_decision_column(self):
        self.own_term.start_date = date(2025, 9, 1)
        self.own_term.end_date = date(2025, 12, 15)
        self.own_term.save()
        self.own_template.refresh_from_db()
        passing_result = StudentResult.objects.get(student=self.student, term=self.own_term)
        passing_result.test_score = Decimal('30')
        passing_result.exam_score = Decimal('50')
        passing_result.save()
        StudentResult.objects.create(
            student=self.other_student,
            class_subject=self.class_subject,
            term=self.own_term,
            result_template=self.own_template,
            test_score=Decimal('10'),
            exam_score=Decimal('20'),
            tenant=self.tenant,
        )
        teacher_user = get_user_model().objects.create_user(
            username='broadsheet-teacher',
            first_name='Class',
            last_name='Teacher',
        )
        teacher = Teacher.objects.create(
            user=teacher_user,
            employee_id='BRD001',
            tenant=self.tenant,
        )
        ClassTeacher.objects.create(
            teacher=teacher,
            school_class=self.school_class,
            subject=self.subject,
            is_class_teacher=True,
            tenant=self.tenant,
        )
        admin = get_user_model().objects.create_superuser(
            username='broadsheet-admin',
            password='secret123',
            email='broadsheet-admin@example.com',
        )
        self.client.force_login(admin)

        selector_response = self.client.get('/results/broadsheet/select/', {
            'school_class': str(self.school_class.pk),
            'academic_session': self.own_term.academic_year,
            'term': str(self.own_term.pk),
            'score_filter': 'below',
            'show_decision': '1',
            'show_breakdown': '1',
        })

        self.assertEqual(selector_response.status_code, 302)
        self.assertIn(f'/results/broadsheet/{self.school_class.pk}/{self.own_term.pk}/', selector_response.url)
        self.assertIn('score_filter=below', selector_response.url)
        self.assertIn('show_breakdown=1', selector_response.url)

        broadsheet_response = self.client.get(selector_response.url)

        self.assertEqual(broadsheet_response.status_code, 200)
        self.assertContains(broadsheet_response, '2025/2026')
        self.assertContains(broadsheet_response, '15/12/2025')
        self.assertContains(broadsheet_response, 'Class Teacher')
        self.assertContains(broadsheet_response, 'Repeat')
        self.assertContains(broadsheet_response, 'Test: 10.0')
        self.assertContains(broadsheet_response, 'Exam: 20.0')
        self.assertContains(broadsheet_response, 'Total: 30.0')
        self.assertContains(broadsheet_response, 'Students with 50% and above:</strong> 1')
        self.assertContains(broadsheet_response, 'Students below 50%:</strong> 1')
        self.assertNotContains(broadsheet_response, 'Position')
        self.assertContains(broadsheet_response, self.other_student.full_name())
        self.assertNotContains(broadsheet_response, self.student.full_name())

        above_threshold_response = self.client.get(
            f'/results/broadsheet/{self.school_class.pk}/{self.own_term.pk}/',
            {'academic_session': self.own_term.academic_year, 'score_filter': 'above'},
        )

        self.assertContains(above_threshold_response, self.student.full_name())
        self.assertNotContains(above_threshold_response, self.other_student.full_name())

        all_students_response = self.client.get(
            f'/results/broadsheet/{self.school_class.pk}/{self.own_term.pk}/',
            {'academic_session': self.own_term.academic_year},
        )
        names = [item['student'].full_name() for item in all_students_response.context['broadsheet_data']]
        self.assertEqual(names, sorted(names, key=str.casefold))
