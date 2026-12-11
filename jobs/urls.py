from django.urls import path

from jobs import views

urlpatterns = [
    path("", views.job_list, name="job_list"),
    path("jobs/new", views.new_transfer, name="new_transfer"),
    path("jobs/status", views.job_statuses, name="job_statuses"),
    path("jobs/<int:pk>", views.job_detail, name="job_detail"),
    path("jobs/<int:pk>/log", views.job_log, name="job_log"),
    path("jobs/<int:pk>/cancel", views.cancel, name="job_cancel"),
    path("jobs/<int:pk>/target-login", views.target_login, name="job_target_login"),
    path("jobs/<int:pk>/retry", views.retry, name="job_retry"),
    path("jobs/<int:pk>/confirm", views.confirm, name="job_confirm"),
]
