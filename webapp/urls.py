from django.contrib import admin
from django.urls import include, path

from webapp import views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("accounts/", include("django.contrib.auth.urls")),
    path("healthz", views.healthz),
    path("", include("jobs.urls")),
]
