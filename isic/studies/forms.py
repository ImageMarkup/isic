from typing import TYPE_CHECKING

from django import forms
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db.models import Min
from django.db.models.query_utils import Q

from isic.studies.models import Question, Response, Study

if TYPE_CHECKING:
    from django.db.models.query import QuerySet


def parse_user_identifiers(value: str) -> list[int]:
    values = {e.strip() for e in value.splitlines() if e.strip()}
    user_pks = set()

    for email_or_hash_id in values:
        user = User.objects.filter(
            Q(is_active=True)
            & (
                Q(profile__hash_id__iexact=email_or_hash_id)
                | Q(emailaddress__email__iexact=email_or_hash_id, emailaddress__verified=True)
            )
        ).first()
        if not user:
            raise ValidationError(
                f"No active user has the hash ID or verified email address {email_or_hash_id}. "
                "If they have an account, ask them for the hash ID shown next to their email "
                "at the top of the site."
            )

        user_pks.add(user.pk)

    return list(user_pks)


class StudyTaskForm(forms.Form):
    """
    A dynamically generated form for a StudyTask.

    Takes an iterable of Question objects and creates fields named
    after the question id and have the proper field generated from
    Question.to_form_field.
    """

    start_time = forms.DateTimeField(widget=forms.HiddenInput())

    def __init__(self, *args, **kwargs):
        # Note: questions must be annotated with a required attribute
        questions: QuerySet[Question] = kwargs.pop("questions")
        self.questions = {x.pk: x for x in questions}

        num_diagnosis_questions = len(
            [question for question in questions if question.type == Question.QuestionType.DIAGNOSIS]
        )
        if num_diagnosis_questions > 1:
            # this is a hack because passing a per-question version of recent diagnoses is
            # unreasonably difficult.
            raise ValueError("Only one diagnosis question is allowed per study.")
        elif num_diagnosis_questions == 1:
            # the study and user are necessary for diagnosis questions in order to compute
            # the recently used diagnoses
            self.study = kwargs.pop("study")
            self.user = kwargs.pop("user")

            # get a list of the diagnoses as they were used in the responses to this question,
            # from this user. this makes the recent diagnoses list an append-only list which
            # keeps the same order from question to question.
            self.recent_diagnoses = (
                Response.objects.none()
                if not self.user.is_authenticated
                else Response.objects.filter(
                    question=next(
                        question
                        for question in questions
                        if question.type == Question.QuestionType.DIAGNOSIS
                    ),
                    annotation__study=self.study,
                    annotation__annotator_id=self.user,
                )
                .values("choice__text")
                .alias(earliest_created=Min("created"))
                .order_by("earliest_created")
                .values("choice__id", "choice__text")
            )

            self.recent_diagnoses = [
                {"id": x["choice__id"], "text": x["choice__text"]} for x in self.recent_diagnoses
            ]

        # remove study/user from kwargs before passing to super
        kwargs.pop("study", None)

        kwargs.pop("user", None)

        super().__init__(*args, **kwargs)
        for question in questions:
            # field names for django forms must be strings
            self.fields[str(question.pk)] = question.to_form_field(required=question.required)


class BaseStudyForm(forms.Form):
    fields = forms.fields_for_model(Study)

    name = fields["name"]
    description = fields["description"]
    attribution = fields["attribution"]
    collection = fields["collection"]
    public = fields["public"]
    zoomable = fields["zoomable"]

    def __init__(self, *args, **kwargs):
        collections = kwargs.pop("collections")
        self.user = kwargs.pop("user")
        super().__init__(*args, **kwargs)
        self.fields["collection"].initial = collections

    annotators = forms.CharField()

    def clean_annotators(self) -> list[int]:
        return parse_user_identifiers(self.cleaned_data["annotators"])

    def clean_collection(self) -> bool:
        value = self.cleaned_data["collection"]

        # creating a study locks the collection, so being able to see the collection is not enough.
        if not self.user.has_perm("core.edit_collection", value):
            raise ValidationError("You can only create a study for a collection you own.")

        return value


class OfficialQuestionForm(forms.Form):
    question_id = forms.IntegerField(widget=forms.HiddenInput())
    required = forms.BooleanField(required=False)


class CustomQuestionForm(forms.Form):
    prompt = forms.CharField()
    question_type = forms.ChoiceField(
        choices=[
            (Question.QuestionType.SELECT.value, "Single Select"),
            (Question.QuestionType.MULTISELECT.value, "Multi Select"),
        ],
        initial=Question.QuestionType.SELECT.value,
    )
    choices = forms.CharField(
        help_text="A list of possible choices, one per line.", widget=forms.Textarea()
    )
    required = forms.BooleanField(required=False)

    def clean_choices(self) -> list[str]:
        value: str = self.cleaned_data["choices"]
        return [s.strip() for s in value.splitlines()]


class StudyEditForm(forms.Form):
    fields = forms.fields_for_model(Study)

    name = fields["name"]
    description = fields["description"]
    zoomable = fields["zoomable"]


class StudyAddAnnotatorsForm(forms.Form):
    annotators = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text="A list of email addresses or hash IDs (one per line) of the annotators to add.",
    )

    def clean_annotators(self) -> list[int]:
        return parse_user_identifiers(self.cleaned_data["annotators"])
