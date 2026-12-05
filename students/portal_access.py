from settingsapp.tenant_utils import get_request_tenant
from .models import Student


GUARDIAN_PORTAL_STUDENT_SESSION_KEY = 'guardian_portal_student_id'


def get_portal_student(request):
    tenant = get_request_tenant(request)
    if tenant is None or not request.user.is_authenticated:
        return None

    selected_student_id = request.session.get(GUARDIAN_PORTAL_STUDENT_SESSION_KEY)
    if selected_student_id:
        from lms.models import GuardianWardAccess

        grant = GuardianWardAccess._base_manager.filter(
            tenant=tenant,
            student_id=selected_student_id,
            user=request.user,
            is_active=True,
            student__status='active',
            student__guardian_email__iexact=request.user.email,
        ).select_related('student').first()
        if grant:
            return grant.student
        request.session.pop(GUARDIAN_PORTAL_STUDENT_SESSION_KEY, None)

    try:
        student = request.user.student_profile
    except (AttributeError, Student.DoesNotExist):
        return None
    if student.tenant_id != tenant.pk:
        return None
    return student


def is_guardian_portal_request(request, student=None):
    selected_student_id = request.session.get(GUARDIAN_PORTAL_STUDENT_SESSION_KEY)
    if not selected_student_id:
        return False
    if student is not None and str(student.pk) != str(selected_student_id):
        return False
    return get_portal_student(request) is not None
