import uuid

from django import forms

from jobs.models import OmeroServer, TransferJob
from jobs.preflight import Credentials, credentials
from jobs.services import JobSpec
from omero_transfer.objects import InvalidObject, expand_ids, validate_object

AUTH_CHOICES = [("password", "Username and password"), ("token", "SSO session token")]
SIDES = ("source", "target")

# Shown behind a "?" next to the fields new users get stuck on.
TIPS = {
    "group": "The OMERO group that owns the data, or receives it. Name or number. "
    "On the target it must already exist, and you must be a member.",
    "token": "Log in to this server's OMERO.web, follow \"obtain a session token "
    'here", paste the code. Tokens expire; get a new one if refused.',
    "object_spec": "The object you want to transfer, for example Dataset:1. To find "
    "its ID, go to OMERO.web, click the item and look at the right panel.",
    "merge": "Ticked: images go into the existing Project or Dataset with the same "
    "name. Not ticked: a new one is created, even if the name exists.",
}


def _tip(field: forms.Field, name: str) -> forms.Field:
    field.tip = TIPS[name]
    return field


def _token_field(prefix: str, required: bool) -> dict[str, forms.Field]:
    field = forms.CharField(
        label="Session token", required=required, widget=forms.PasswordInput
    )
    return {f"{prefix}token": _tip(field, "token")}


def _credential_fields(prefix: str) -> dict[str, forms.Field]:
    return {
        f"{prefix}auth": forms.ChoiceField(
            label="Log in with",
            choices=AUTH_CHOICES,
            initial="password",
            widget=forms.RadioSelect,
        ),
        f"{prefix}user": forms.CharField(label="Username", required=False),
        f"{prefix}password": forms.CharField(
            label="Password", required=False, strip=False, widget=forms.PasswordInput
        ),
        **_token_field(prefix, required=False),
    }


def _check_credentials(form: forms.Form, prefix: str) -> None:
    data = form.cleaned_data
    if data.get(f"{prefix}auth") == "token":
        required = [f"{prefix}token"]
    else:
        required = [f"{prefix}user", f"{prefix}password"]
    for name in required:
        if not data.get(name):
            form.add_error(name, "This field is required.")


def _token_credentials(data: dict, prefix: str) -> Credentials:
    return credentials("token", "", "", data[f"{prefix}token"])


def _credentials(data: dict, prefix: str) -> Credentials:
    return credentials(
        data[f"{prefix}auth"],
        data[f"{prefix}user"],
        data[f"{prefix}password"],
        data[f"{prefix}token"],
    )


class NewTransferForm(forms.Form):
    # New for every blank form, kept when the form is shown again with errors:
    # posting the same form twice (reload, or again after a proxy timeout)
    # leads to the one job it created.
    submission_id = forms.UUIDField(widget=forms.HiddenInput, initial=uuid.uuid4)
    object_spec = _tip(
        forms.CharField(
            label="What to transfer",
            help_text="For example Image:19, Dataset:1,4,7, Project:1 or Image:19-25",
            max_length=TransferJob._meta.get_field("object_spec").max_length,
        ),
        "object_spec",
    )
    merge = _tip(
        forms.BooleanField(label="Merge into existing container", required=False),
        "merge",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # One way only: from other servers into ours. Logins to ours use a token.
        enabled = OmeroServer.objects.filter(enabled=True)
        for side in SIDES:
            ours = side == "target"
            self.fields[f"{side}_server"] = forms.ModelChoiceField(
                label="Server", queryset=enabled.filter(receives_data=ours)
            )
            self.fields.update(
                _token_field("target_", required=True)
                if ours
                else _credential_fields(f"{side}_")
            )
            self.fields[f"{side}_group"] = _tip(
                forms.CharField(label="Group", help_text="Name or numeric ID"), "group"
            )

    @property
    def source_fields(self) -> list:
        return [self[name] for name in self.fields if name.startswith("source_")]

    @property
    def target_fields(self) -> list:
        return [self[name] for name in self.fields if name.startswith("target_")]

    def clean_object_spec(self) -> str:
        try:
            value = validate_object(self.cleaned_data["object_spec"])
            expand_ids(value)  # rejects backwards and huge ranges
            return value
        except InvalidObject as error:
            raise forms.ValidationError(str(error)) from error

    def clean(self):
        _check_credentials(self, "source_")
        return self.cleaned_data

    def credentials(self, side: str) -> Credentials:
        if side == "target":
            return _token_credentials(self.cleaned_data, "target_")
        return _credentials(self.cleaned_data, f"{side}_")

    def spec(self) -> JobSpec:
        data = self.cleaned_data
        return JobSpec(
            source=data["source_server"],
            target=data["target_server"],
            source_group=data["source_group"],
            target_group=data["target_group"],
            object_spec=data["object_spec"],
            merge=data["merge"],
        )


class TargetLoginForm(forms.Form):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.update(_token_field("target_", required=True))

    def credentials(self) -> Credentials:
        return _token_credentials(self.cleaned_data, "target_")
