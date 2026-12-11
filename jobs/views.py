from dataclasses import replace

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from jobs import checklist
from jobs.formatting import human_size
from jobs.forms import NewTransferForm, TargetLoginForm
from jobs.models import TransferJob
from jobs.preflight import PreflightFailed, discard_login, field_errors, preflight
from jobs.services import (
    AlreadySubmitted,
    ArchiveMissing,
    WrongState,
    cancel_job,
    confirm_result,
    provide_target_login,
    retry_unpack,
    submit_job,
)
from omero_transfer.errors import OmeroError
from omero_transfer.secrets import user_label

RUNNING = ("queued", "packing", "unpacking")
LOG_PAGE = 500
FINISHED_PAGE = 50


def _own_job(request, pk) -> TransferJob:
    """Users only ever see their own jobs; anyone else's is a 404."""
    return get_object_or_404(
        TransferJob.objects.select_related("source", "target"),
        pk=pk,
        owner=request.user,
    )


def job_list(request):
    jobs = TransferJob.objects.filter(owner=request.user).select_related(
        "source", "target"
    )
    ongoing = list(jobs.ongoing())
    positions = TransferJob.objects.queue_positions()
    for job in ongoing:
        job.ahead = positions.get(job.pk)
    finished = jobs.finished()
    show_all = request.GET.get("finished") == "all"
    return render(
        request,
        "jobs/list.html",
        {
            "ongoing": ongoing,
            "finished": finished if show_all else finished[:FINISHED_PAGE],
            "finished_count": finished.count(),
            "show_all": show_all,
        },
    )


def job_statuses(request):
    """Status of each ongoing job, polled by the Transfers tab to notice changes."""
    jobs = TransferJob.objects.filter(owner=request.user).ongoing()
    return JsonResponse(
        {"jobs": {str(pk): s for pk, s in jobs.values_list("pk", "status")}}
    )


@sensitive_post_parameters("source_password", "source_token", "target_token")
def new_transfer(request):
    form = NewTransferForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        submission_id = form.cleaned_data["submission_id"]
        earlier = TransferJob.objects.filter(
            owner=request.user, submission_id=submission_id
        ).first()
        if earlier:
            return _already_submitted(request, earlier)
        source = form.credentials("source")
        target = form.credentials("target")
        try:
            checked = preflight(form.spec(), source, target)
        except PreflightFailed as failed:
            _add_errors(form, failed.errors)
        else:
            try:
                job = submit_job(
                    request.user,
                    replace(form.spec(), estimated_bytes=checked.estimated_bytes),
                    user_label(source.user),
                    checked.source_session,
                    target_session=checked.target_session,
                    target_user_label=user_label(target.user),
                    notes=checked.notes,
                    submission_id=submission_id,
                )
            except AlreadySubmitted as duplicate:
                # A parallel post of the same form won; these logins are not needed.
                spec = form.spec()
                discard_login(spec.source.cli(checked.source_session), source)
                discard_login(spec.target.cli(checked.target_session), target)
                if duplicate.job.owner_id != request.user.pk:
                    form.add_error(None, "This form was already used; reload it.")
                    return render(request, "jobs/new.html", {"form": form})
                return _already_submitted(request, duplicate.job)
            for warning in checked.warnings:
                messages.warning(request, warning)
            return redirect("job_detail", pk=job.pk)
    return render(request, "jobs/new.html", {"form": form})


def _already_submitted(request, job: TransferJob):
    messages.info(request, "This transfer was already submitted.")
    return redirect("job_detail", pk=job.pk)


def job_detail(request, pk, target_form=None):
    job = _own_job(request, pk)
    if target_form is None and job.status == "awaiting_target_login":
        target_form = TargetLoginForm()
    if job.status == "queued":
        job.ahead = job.queue_ahead()
    return render(
        request,
        "jobs/detail.html",
        {
            "job": job,
            "target_form": target_form,
            "can_cancel": job.status in (*RUNNING, "awaiting_target_login"),
            "can_retry": job.status == "failed"
            and job.pack_finished_at is not None
            and job.archive_path.exists(),
            "archive_size": human_size(job.archive_size_bytes)
            if job.archive_size_bytes is not None
            else None,
            "heading": checklist.HEADING.format(server=job.target.name),
            "checklist": checklist.CHECKLIST,
            "not_copied": checklist.NOT_COPIED,
            "running": job.status in RUNNING,
            "log_page": LOG_PAGE,
        },
    )


def job_log(request, pk):
    job = _own_job(request, pk)
    after = request.GET.get("after", "")
    lines = job.lines.filter(id__gt=int(after) if after.isdigit() else 0)
    return JsonResponse(
        {
            "lines": [
                {"id": line.id, "at": line.at.isoformat(), "text": line.text}
                for line in lines[:LOG_PAGE]
            ],
            "status": job.status,
            "done": job.status not in RUNNING,
            "progress": _progress(job),
        }
    )


def _progress(job: TransferJob) -> dict | None:
    progress = job.pack_progress()
    if progress is None or progress.get("zipping"):
        return progress
    done, total = progress["done"], progress["total"]
    text = (
        f"about {human_size(done)} of {human_size(total)}"
        if total
        else f"{human_size(done)} so far"
    )
    return {**progress, "text": text}


@require_POST
def cancel(request, pk):
    return _act(request, _own_job(request, pk), cancel_job, "Cancelling the transfer.")


@require_POST
def retry(request, pk):
    job = _own_job(request, pk)
    try:
        started = retry_unpack(job, request.user)
    except (WrongState, ArchiveMissing) as error:
        messages.error(request, str(error))
    else:
        messages.success(
            request,
            "Retrying the unpack with your earlier target login."
            if started
            else "Log in to the target to unpack again.",
        )
    return redirect("job_detail", pk=job.pk)


@require_POST
def confirm(request, pk):
    return _act(
        request, _own_job(request, pk), confirm_result, "Done. The archive was deleted."
    )


@sensitive_post_parameters("target_token")
@require_POST
def target_login(request, pk):
    job = _own_job(request, pk)
    form = TargetLoginForm(request.POST)
    if form.is_valid():
        creds = form.credentials()
        try:
            provide_target_login(job, request.user, creds)
        except OmeroError as error:
            _add_errors(form, field_errors("target", error, creds))
        except (WrongState, ArchiveMissing) as error:
            messages.error(request, str(error))
            return redirect("job_detail", pk=job.pk)
        else:
            return redirect("job_detail", pk=job.pk)
    return job_detail(request, pk, target_form=form)


def _act(request, job, action, success: str):
    try:
        action(job, request.user)
    except (WrongState, ArchiveMissing) as error:
        messages.error(request, str(error))
    else:
        messages.success(request, success)
    return redirect("job_detail", pk=job.pk)


def _add_errors(form, errors: dict[str, str]) -> None:
    for field, message in errors.items():
        form.add_error(field if field in form.fields else None, message)
