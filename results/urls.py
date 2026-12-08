from django.urls import path
from . import views

urlpatterns = [
    path('', views.results_home, name='results_home'),
    path('select-class/', views.select_class_for_report_card, name='select_class_for_report_card'),
    path('class/<int:class_id>/<int:term_id>/students/', views.report_card_student_list, name='report_card_student_list'),
    path('class/<int:class_id>/<int:term_id>/', views.class_results, name='class_results'),
    path('broadsheet/select/', views.select_broadsheet, name='select_broadsheet'),
    path('student/<int:student_id>/<int:term_id>/', views.student_report_card, name='student_report_card'),
    path('broadsheet/<int:class_id>/<int:term_id>/', views.broadsheet, name='broadsheet'),
    path('lookup/', views.student_results_by_admission, name='student_results_lookup'),

    # Weekly assessment views
    path('weekly-assessment/', views.weekly_assessment_dashboard, name='weekly_assessment_dashboard'),
    path('weekly-assessment/student/', views.student_weekly_assessment_view, name='student_weekly_assessment_view'),
    path('weekly-assessment/teacher/', views.teacher_weekly_assessment_view, name='teacher_weekly_assessment_view'),
    path('weekly-assessment/bulk-entry/<int:class_id>/<int:term_id>/', views.bulk_weekly_assessment_entry, name='bulk_weekly_assessment_entry'),
    path('weekly-assessment/record/<int:pk>/edit/', views.edit_weekly_assessment_record, name='edit_weekly_assessment_record'),
    path('weekly-assessment/record/<int:pk>/delete/', views.delete_weekly_assessment_record, name='delete_weekly_assessment_record'),
    
    # Teacher results views
    path('teacher/results/', views.teacher_results_list, name='teacher_results_list'),
    path('teacher/class/<int:class_id>/<int:term_id>/', views.teacher_class_results, name='teacher_class_results'),
    path('teacher/class/<int:class_id>/<int:term_id>/bulk-entry/', views.bulk_result_entry, name='bulk_result_entry'),
    path('teacher/edit/<int:result_id>/', views.teacher_edit_student_result, name='teacher_edit_result'),
    path('teacher/print/<int:student_id>/<int:term_id>/', views.teacher_print_results, name='teacher_print_results'),
    path('teacher/broadsheet/<int:class_id>/<int:term_id>/', views.teacher_print_broadsheet, name='teacher_print_broadsheet'),
    
    # Teacher report card editing
    path('teacher/report-card/<int:student_id>/<int:term_id>/edit/', views.teacher_edit_report_card, name='teacher_edit_report_card'),
    path('teacher/report-card/<int:student_id>/<int:term_id>/comments/', views.teacher_view_report_card_comments, name='teacher_report_card_comments'),
    
    # Admin: Result publication
    path('admin/publish/<int:result_id>/', views.publish_result, name='publish_result'),
    path('admin/unpublish/<int:result_id>/', views.unpublish_result, name='unpublish_result'),
    path('admin/publish-class/<int:class_id>/<int:term_id>/', views.publish_class_results, name='publish_class_results'),
    path('admin/unpublish-class/<int:class_id>/<int:term_id>/', views.unpublish_class_results, name='unpublish_class_results'),
    
    # Legacy URLs for backward compatibility
    path('report/<int:student_id>/<int:exam_id>/', views.report_card, name='report_card'),
    path('promotions/', views.promotions_list, name='promotions_list'),
    path('promote/<int:student_id>/<int:exam_id>/', views.promote_student, name='promote_student'),
]
