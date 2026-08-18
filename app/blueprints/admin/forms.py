"""Backend forms."""

from __future__ import annotations

from flask_wtf import FlaskForm
from wtforms import (
    BooleanField,
    FieldList,
    FormField,
    HiddenField,
    IntegerField,
    PasswordField,
    SelectField,
    StringField,
    TextAreaField,
)
from wtforms.validators import DataRequired, Email, Length, Optional, ValidationError

from ...models import MemberProfile, ROLES, STATUSES


class ArticleForm(FlaskForm):
    title = StringField("Title", validators=[DataRequired(), Length(max=300)])
    slug = StringField("Slug", validators=[Optional(), Length(max=200)])
    excerpt = TextAreaField("Excerpt", validators=[Optional(), Length(max=500)])
    body_markdown = TextAreaField("Body", validators=[Optional()])
    category = StringField("Category", validators=[Optional(), Length(max=80)])
    status = SelectField("Status", choices=[(s, s) for s in STATUSES])
    featured = BooleanField("Feature on the home page")
    thumbnail_id = IntegerField("Thumbnail", validators=[Optional()])
    note = StringField("Revision note", validators=[Optional(), Length(max=200)])
    # Optimistic locking: the version this edit started from.
    base_version = HiddenField(validators=[Optional()])


class LinkEntryForm(FlaskForm):
    """One row of the member profile's link list. No CSRF: it is a subform."""

    class Meta:
        csrf = False

    # Named `text` rather than `label` so it does not shadow WTForms' own
    # `field.label` when the subform is rendered.
    text = StringField("Label", validators=[Optional(), Length(max=40)])
    url = StringField("URL", validators=[Optional(), Length(max=300)])

    def validate_url(self, field) -> None:
        value = (field.data or "").strip()
        if not value:
            return
        if not value.startswith("https://"):
            raise ValidationError("Links must start with https://")
        if len(value) < len("https://") + 3:
            raise ValidationError("That does not look like a complete address.")


class ProfileForm(FlaskForm):
    display_name = StringField("Name or alias", validators=[Optional(), Length(max=120)])
    public_role = StringField("Role", validators=[Optional(), Length(max=120)])
    bio_markdown = TextAreaField("Background", validators=[Optional(), Length(max=2000)])
    photo_id = IntegerField("Photo", validators=[Optional()])
    links = FieldList(FormField(LinkEntryForm), min_entries=MemberProfile.MAX_LINKS,
                      max_entries=MemberProfile.MAX_LINKS)
    listed = BooleanField("Show me on the members page")

    def validate_listed(self, field) -> None:
        if field.data and not (self.display_name.data or "").strip():
            raise ValidationError("Add the name or alias you want shown before switching this on.")

    def validate_links(self, field) -> None:
        for entry in field.entries:
            data = entry.form.data
            if (data.get("url") or "").strip() and not (data.get("text") or "").strip():
                raise ValidationError("Give every link a label, so readers know where it goes.")


class UserForm(FlaskForm):
    email = StringField("Email", validators=[DataRequired(), Email(), Length(max=255)])
    name = StringField("Name", validators=[DataRequired(), Length(max=120)])
    role = SelectField("Role", choices=[(r, r) for r in ROLES])
    password = PasswordField("Password", validators=[Optional(), Length(min=12, max=200)])


class PrincipleForm(FlaskForm):
    """One entry of the home page's beliefs section."""

    heading = StringField("Principle", validators=[DataRequired(), Length(max=300)])
    body = TextAreaField("Explanation", validators=[Optional(), Length(max=600)])


class BeliefsHeadingForm(FlaskForm):
    heading = StringField("Section heading", validators=[DataRequired(), Length(max=120)])


class ConfirmForm(FlaskForm):
    """Bare CSRF-protected form for destructive POST buttons."""
