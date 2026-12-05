from django.shortcuts import render, redirect
from django.contrib.auth import authenticate, login
from django.contrib.auth.models import User
from django.contrib.auth.views import PasswordResetView, PasswordResetConfirmView
from django.contrib.auth.forms import PasswordResetForm
from django.urls import reverse_lazy
from django.contrib import messages
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods
from django.contrib.auth.decorators import login_required
from django.views.generic import FormView
from django.contrib.auth.forms import AuthenticationForm
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from .forms import StudentSignUpForm, UserProfileForm
from .models import Profile
from settingsapp.tenant_utils import get_request_tenant, user_has_tenant_access, user_is_tenant_admin, ensure_user_tenant_membership


@login_required
def user_profile(request):
    """User profile page"""
    if request.method == 'POST':
        form = UserProfileForm(request.POST, instance=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, 'Your profile has been updated successfully!')
            return redirect('profile')
        else:
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f'{field}: {error}')
    else:
        form = UserProfileForm(instance=request.user)

    return render(request, 'accounts/profile.html', {'form': form})


@require_http_methods(["GET", "POST"])
def student_signup(request):
    """Student sign up view"""
    if request.user.is_authenticated:
        return redirect('home')

    if request.method == 'POST':
        form = StudentSignUpForm(request.POST)
        if form.is_valid():
            user = form.save()
            tenant = get_request_tenant(request)
            if tenant is not None:
                ensure_user_tenant_membership(
                    user,
                    tenant,
                    form.cleaned_data['requested_group'].lower(),
                    is_active=True,
                )
            messages.success(
                request,
                f'Welcome {user.username}! Your account has been created successfully and is pending admin approval.'
            )
            return redirect('login')
        else:
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f'{field}: {error}')
    else:
        form = StudentSignUpForm()

    return render(request, 'accounts/signup.html', {'form': form})


@login_required
def tenant_approval_queue(request):
    tenant = get_request_tenant(request)
    if not user_is_tenant_admin(request.user, tenant=tenant):
        return redirect('home')

    pending_memberships = request.user.tenant_memberships.model.objects.filter(
        tenant=tenant,
        is_active=True,
        role__in=['teacher', 'staff', 'student'],
        user__profile__is_approved=False,
    ).select_related('user', 'user__profile').order_by('user__username')

    if request.method == 'POST':
        membership_id = request.POST.get('membership_id')
        membership = pending_memberships.filter(pk=membership_id).first()
        if membership is not None:
            profile = membership.user.profile
            profile.is_approved = True
            profile.approved_at = timezone.now()
            profile.approved_by = request.user
            profile.save(update_fields=['is_approved', 'approved_at', 'approved_by'])
            messages.success(request, f'{membership.user.username} approved for {tenant.name}.')
        return redirect('tenant_approval_queue')

    return render(request, 'accounts/tenant_approval_queue.html', {
        'tenant': tenant,
        'pending_memberships': pending_memberships,
    })


class StudentPasswordResetView(PasswordResetView):
    """Custom password reset view for students"""
    form_class = PasswordResetForm
    template_name = 'accounts/password_reset.html'
    email_template_name = 'accounts/password_reset_email.html'
    subject_template_name = 'accounts/password_reset_subject.txt'
    success_url = reverse_lazy('password_reset_done')


class StudentPasswordResetConfirmView(PasswordResetConfirmView):
    """Custom password reset confirm view"""
    template_name = 'accounts/password_reset_confirm.html'
    success_url = reverse_lazy('password_reset_complete')


def password_reset_done(request):
    """Password reset done page"""
    return render(request, 'accounts/password_reset_done.html')


def password_reset_complete(request):
    """Password reset complete page"""
    return render(request, 'accounts/password_reset_complete.html')


class CustomLoginView(FormView):
    """Custom login view that checks user approval status"""
    form_class = AuthenticationForm
    template_name = 'accounts/login.html'
    success_url = reverse_lazy('home')

    def is_ajax(self):
        return self.request.headers.get('x-requested-with') == 'XMLHttpRequest'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['next'] = self.request.POST.get('next') or self.request.GET.get('next', '')
        return context

    def get_success_url(self):
        redirect_to = self.request.POST.get('next') or self.request.GET.get('next')
        if redirect_to and url_has_allowed_host_and_scheme(
            redirect_to,
            allowed_hosts={self.request.get_host()},
            require_https=self.request.is_secure(),
        ):
            return redirect_to
        return super().get_success_url()

    def json_success(self, message, redirect_url=None):
        data = {'success': True, 'message': message}
        if redirect_url:
            data['redirect_url'] = redirect_url
        return JsonResponse(data)

    def json_error(self, errors, status=200):
        return JsonResponse({'success': False, 'errors': errors}, status=status)

    def form_valid(self, form):
        username = form.cleaned_data.get('username')
        password = form.cleaned_data.get('password')
        user = authenticate(username=username, password=password)

        if user is not None:
            if user.is_active:
                tenant = get_request_tenant(self.request)
                if not user.is_superuser and tenant is not None and not user_has_tenant_access(user, tenant):
                    error_message = 'This account is not assigned to this school. Please contact the school administrator.'
                    messages.error(self.request, error_message)
                    if self.is_ajax():
                        return self.json_error([error_message])
                    return self.form_invalid(form)

                profile = getattr(user, 'profile', None)
                profile_approved = bool(profile and profile.is_approved)
                open_learning_approved = False
                if tenant is None:
                    from lms.models import OpenLearningAccount

                    open_learning_approved = OpenLearningAccount.objects.filter(
                        user=user,
                        is_active=True,
                    ).exists()

                if profile_approved or open_learning_approved:
                    login(self.request, user)
                    messages.success(self.request, f'Welcome back, {user.username}!')
                    if self.is_ajax():
                        return self.json_success(
                            f'Welcome back, {user.username}!',
                            redirect_url=str(self.get_success_url())
                        )
                    return super().form_valid(form)

                if profile is None:
                    error_message = 'Your profile is not set up properly. Please contact an administrator.'
                    messages.error(self.request, error_message)
                    if self.is_ajax():
                        return self.json_error([error_message])
                    return self.form_invalid(form)
                error_message = 'Your account is pending admin approval. Please wait for an administrator to review and approve your registration.'
                messages.error(self.request, error_message)
                if self.is_ajax():
                    return self.json_error([error_message])
                return self.form_invalid(form)
            else:
                error_message = 'Your account is inactive. Please contact an administrator.'
                messages.error(self.request, error_message)
                if self.is_ajax():
                    return self.json_error([error_message])
                return self.form_invalid(form)
        else:
            error_message = 'Invalid username or password.'
            messages.error(self.request, error_message)
            if self.is_ajax():
                return self.json_error([error_message])
            return self.form_invalid(form)

    def form_invalid(self, form):
        """Render form with error messages"""
        username = (form.data.get('username') or '').strip()
        password = form.data.get('password')

        errors = []
        if not username:
            errors.append('Please enter your username.')
        if not password:
            errors.append('Please enter your password.')

        if username and password:
            try:
                user = User.objects.get(username=username)
                if not user.check_password(password):
                    errors.append('The password entered for this account is incorrect.')
                elif not user.is_active:
                    errors.append('Your account is inactive. Please contact an administrator.')
                else:
                    errors.append('Unable to log in. Please check your details and try again.')
            except User.DoesNotExist:
                errors.append('No account was found with that username.')

        for error in errors:
            messages.error(self.request, error)

        if self.is_ajax():
            return self.json_error(errors)

        return self.render_to_response(self.get_context_data(form=form))
