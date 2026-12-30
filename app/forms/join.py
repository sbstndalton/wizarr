from flask import has_request_context, request, session
from flask_wtf import FlaskForm
from wtforms import PasswordField, StringField
from wtforms.validators import DataRequired, Email, EqualTo, Length, Optional, Regexp

from app.forms.validators import (
    USERNAME_ALLOWED_CHARS_MESSAGE,
    USERNAME_LENGTH_MESSAGE,
    USERNAME_MAX_LENGTH,
    USERNAME_MIN_LENGTH,
    USERNAME_PATTERN,
    strip_filter,
)
from app.services.fork_signup import SignupRules, username_from_link


class JoinForm(FlaskForm):
    username = StringField(
        "Username",
        filters=[strip_filter],
        validators=[
            DataRequired(),
            Length(
                min=USERNAME_MIN_LENGTH,
                max=USERNAME_MAX_LENGTH,
                message=USERNAME_LENGTH_MESSAGE,
            ),
            Regexp(USERNAME_PATTERN, message=USERNAME_ALLOWED_CHARS_MESSAGE),
        ],
    )
    email = StringField(
        "Email",
        filters=[strip_filter],
        validators=[Optional(), Email()],
    )
    password = PasswordField(
        "Password",
    )
    confirm_password = PasswordField(
        "Confirm password",
        validators=[
            EqualTo("password", message="Passwords must match."),
        ],
    )
    code = StringField(
        "Invite Code",
        filters=[strip_filter],
        validators=[DataRequired(), Length(min=6, max=10)],
        render_kw={"minlength": 6, "maxlength": 10},
    )

    # Fork: what the invitation's servers need, see app/services/fork_signup.py
    rules = SignupRules()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if has_request_context() and request.method == "GET" and not self.username.data:
            code = (request.view_args or {}).get("code") or ""
            asked = request.args.get("username", "")
            if not asked and code.lower() == session.get("invite_prefill_code"):
                asked = session.get("invite_prefill_username", "")
            self.username.data = username_from_link(asked)

    def validate(self, extra_validators=None):
        valid = super().validate(extra_validators)
        if self.rules.needs_email and not self.email.data:
            self.email.errors = ("This field is required.",)
            valid = False
        if error := self.rules.password_error(self.password.data or ""):
            self.password.errors = (error,)
            valid = False
        return valid
