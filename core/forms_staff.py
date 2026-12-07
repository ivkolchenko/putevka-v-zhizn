from django import forms

from django.contrib.auth import get_user_model

from my_study.models import Course, CourseProgress, Subject
from scholar_form.models import StaffNote

class SetVideoScoreForm(forms.Form):
    score = forms.IntegerField(min_value=0, max_value=100, required=False, label="Баллы (0–100)")
    review = forms.CharField(widget=forms.Textarea, required=False, label="Короткий отзыв")

class SendNotificationForm(forms.Form):
    message = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), label="Сообщение")

DOC_STATUSES = [
    ('PENDING', 'На проверке'),
    ('APPROVED', 'Подтверждено'),
    ('QUESTION', 'Уточнить'),
    ('PENDING_SIGNATURE', 'Ожидает подписи'),
    ('SIGNED', 'Подписан'),
    ('REJECTED_SIGNATURE', 'Подпись отклонена'),
]

class UploadStaffDocForm(forms.Form):
    file = forms.FileField(label="Файл")
    caption = forms.CharField(max_length=255, label="Название/подпись")
    status = forms.ChoiceField(choices=DOC_STATUSES, initial='PENDING', label="Статус")


class SubjectPreparationForm(forms.Form):
    independently = forms.BooleanField(required=False, label="Самостоятельно")
    with_tutor_or_school = forms.BooleanField(required=False, label="С репетитором / в школе")
    not_started = forms.BooleanField(required=False, label="Ещё не начал")

    def __init__(self, *args, has_courses=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.has_courses = has_courses

    def clean(self):
        data = super().clean()
        if data.get("not_started") and (self.has_courses or data.get("independently") or data.get("with_tutor_or_school")):
            self.add_error("not_started", "Совместите отметку «Ещё не начал» только с отсутствием других способов подготовки.")
        return data


class StudyPlanAddSubjectForm(forms.Form):
    subject = forms.ModelChoiceField(
        queryset=Subject.objects.none(),
        label="Предмет ЕГЭ",
        empty_label="Выберите предмет",
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, available_subjects, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["subject"].queryset = available_subjects

class CourseProgressForm(forms.ModelForm):
    course = forms.ModelChoiceField(label="Курс", queryset=Course.objects.none())
    accuracy = forms.DecimalField(label="Верных ответов, %", min_value=0, max_value=100, max_digits=5, decimal_places=2)

    class Meta:
        model = CourseProgress
        fields = ["course", "period", "webinars", "homework", "accuracy"]

    def __init__(self, *args, user_id, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["course"].queryset = Course.objects.filter(
            selections__user_id=user_id, subject__is_olympiad=False,
        ).select_related("school", "subject")


class StudyPlanNoteForm(forms.ModelForm):
    text = forms.CharField(label="Запись", max_length=4000, widget=forms.Textarea(attrs={"rows": 3}))
    responsible = forms.ModelChoiceField(
        label="Ответственный сотрудник",
        queryset=get_user_model().objects.filter(is_staff=True, is_active=True).order_by("username"),
    )

    class Meta:
        model = StaffNote
        fields = ["kind", "text", "responsible"]
        labels = {"kind": "Тип записи"}

    def __init__(self, *args, wellbeing=False, **kwargs):
        super().__init__(*args, **kwargs)
        if wellbeing:
            self.fields.pop("kind")
            self.instance.kind = StaffNote.Kind.WELLBEING
        else:
            self.fields["kind"].choices = [
                (value, label) for value, label in StaffNote.Kind.choices if value != StaffNote.Kind.WELLBEING
            ]
