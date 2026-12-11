import shutil

from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.template.response import TemplateResponse
from django.urls import path

from jobs import health, lifecycle, queue
from jobs.formatting import human_size
from jobs.models import AuditEvent, InvalidTransition, OmeroServer, TransferJob
from jobs.preflight import reserved_bytes
from jobs.services import WrongState, cancel_job

admin.site.site_header = admin.site.site_title = "OMERO transfer admin"


@admin.register(OmeroServer)
class OmeroServerAdmin(admin.ModelAdmin):
    list_display = (
        "name", "host", "effective_port", "web_url", "enabled", "receives_data",
    )  # fmt: skip


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class NeedsUserFilter(admin.SimpleListFilter):
    title = "waiting for the user"
    parameter_name = "needs_user"

    def lookups(self, request, model_admin):
        return [("yes", "Yes")]

    def queryset(self, request, queryset):
        return queryset.needing_user() if self.value() == "yes" else queryset


@admin.register(TransferJob)
class TransferJobAdmin(ReadOnlyAdmin):
    list_display = ("id", "owner", "object_spec", "source", "target", "status")
    list_filter = ("status", NeedsUserFilter, "owner", "target")
    search_fields = ("=id", "object_spec", "owner__username")
    date_hierarchy = "created_at"
    actions = ["cancel_transfers", "fail_stuck_transfers"]
    change_list_template = "admin/jobs/transferjob/change_list.html"

    def has_manage_permission(self, request):
        return request.user.is_superuser

    @admin.action(description="Cancel selected transfers", permissions=["manage"])
    def cancel_transfers(self, request, queryset):
        done, refused = 0, []
        for job in queryset.select_related("source", "target"):
            try:
                cancel_job(job, request.user)
            except WrongState:
                refused.append(f"#{job.pk} ({job.status})")
            else:
                done += 1
        self._report(request, f"Cancelled {done}", "cannot be cancelled", refused)

    @admin.action(description="Mark stuck transfers as failed", permissions=["manage"])
    def fail_stuck_transfers(self, request, queryset):
        running = queue.running_job_ids()
        done, refused = 0, []
        for job in queryset.select_related("source", "target"):
            if job.status not in ("packing", "unpacking") or job.rq_job_id in running:
                refused.append(f"#{job.pk} ({job.status})")
                continue
            try:
                lifecycle.fail(
                    job,
                    "marked as failed by an administrator",
                    logout=True,
                    delete=job.pack_finished_at is None,
                    actor=request.user,
                )
            except InvalidTransition:
                refused.append(f"#{job.pk} (changed meanwhile)")
            else:
                done += 1
        self._report(
            request,
            f"Marked {done} as failed",
            "are not stuck (not packing or unpacking, or a worker runs them)",
            refused,
        )

    def _report(self, request, done: str, why: str, refused: list[str]) -> None:
        self.message_user(request, f"{done}.", messages.SUCCESS)
        if refused:
            self.message_user(
                request, f"These {why}: {', '.join(refused)}.", messages.WARNING
            )

    def get_urls(self):
        storage = path(
            "storage/",
            self.admin_site.admin_view(self.storage_view),
            name="jobs_transferjob_storage",
        )
        return [storage, *super().get_urls()]

    def storage_view(self, request):
        if not request.user.is_superuser:
            raise PermissionDenied
        usage = shutil.disk_usage(settings.TRANSFER_ARCHIVE_ROOT)
        largest = (
            TransferJob.objects.filter(
                archive_deleted_at__isnull=True, archive_size_bytes__isnull=False
            )
            .select_related("owner")
            .order_by("-archive_size_bytes")[:10]
        )
        try:
            workers = health.worker_count()
        except Exception:
            workers = None
        age = health.heartbeat_age()
        context = {
            **self.admin_site.each_context(request),
            "title": "Storage and health",
            "opts": self.model._meta,
            "free": human_size(usage.free),
            "total": human_size(usage.total),
            "reserved": human_size(reserved_bytes()),
            "largest": [(job, human_size(job.archive_size_bytes)) for job in largest],
            "heartbeat_age": None if age is None else round(age),
            "workers": workers,
            "problems": health.problems(),
        }
        return TemplateResponse(request, "admin/jobs/storage.html", context)


@admin.register(AuditEvent)
class AuditEventAdmin(ReadOnlyAdmin):
    list_display = ("at", "actor", "action", "job")
    list_filter = ("action",)
