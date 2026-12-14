from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from webapp import views
from webapp.forms import LimitedAuthenticationForm

urlpatterns = [
    path("admin/", admin.site.urls),
    # Only these two: the other auth pages (password reset, change) need email
    # and are not part of this app.
    path(
        "accounts/login/",
        auth_views.LoginView.as_view(authentication_form=LimitedAuthenticationForm),
        name="login",
    ),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("healthz", views.healthz),
    path("", include("jobs.urls")),
]
