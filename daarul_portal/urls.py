from django.contrib import admin
from django.urls import path, include
from settingsapp import views as settings_views
from django.shortcuts import render
from django.contrib.auth import views as auth_views
from django.conf import settings
from django.conf.urls.static import static
from accounts.views import CustomLoginView
from pages.models import Page
from school_classes.urls import class_urlpatterns, teacher_urlpatterns


def home(request):
    if request.user.is_authenticated and request.user.is_superuser and getattr(request, 'tenant', None) is None:
        return settings_views.platform_home(request)

    pages = Page.objects.filter(
        is_published=True,
        show_on_homepage=True
    )
    # Debug print removed to avoid noisy logs in production

    return render(request, 'home.html', {
        'pages': pages
    })


urlpatterns = [
    path('', include('communication.urls')),

    path('admin/', admin.site.urls),

    path('login/', CustomLoginView.as_view(), name='login'),

    path('', home, name='home'),

    path('accounts/', include('accounts.urls')),
    path('results/', include('results.urls')),
    path('results-admin/', include('results.admin_urls')),
    path('settings/', include('settingsapp.urls')),
    path('gallery/', settings_views.gallery, name='gallery'),
    path('about-us/', settings_views.about_us, name='about_us'),
    path('classes/', include((class_urlpatterns, 'school_classes'))),
    path('students/', include('students.urls')),
    path('student/cbt/', include('cbt.student_urls')),
    path('teacher/cbt/', include('cbt.teacher_urls')),
    path('exams/', include('exams.urls')),
    path('attendance/', include('attendance.urls')),
    path('staff-attendance/', include('staff_attendance.urls')),
    path('announcements/', include('announcements.urls')),
    path('payroll/', include('payroll.urls')),
    path('cbt/', include('cbt.urls')),
    path('timetable/', include('timetable.urls')),
    path('lms/', include('lms.urls')),
    path('', include('pages.urls')),
    path('teachers/', include((teacher_urlpatterns, 'teachers'))),

]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
