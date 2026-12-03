from django.contrib import admin

from jobs.models import AuditEvent, OmeroServer, TransferJob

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


@admin.register(TransferJob)
class TransferJobAdmin(ReadOnlyAdmin):
    list_display = ("id", "owner", "object_spec", "source", "target", "status")
    list_filter = ("status",)


@admin.register(AuditEvent)
class AuditEventAdmin(ReadOnlyAdmin):
    list_display = ("at", "actor", "action", "job")
    list_filter = ("action",)
