from django import VERSION
from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

User = settings.AUTH_USER_MODEL


class Subject(models.Model):
    name = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=120, unique=True)
    is_top = models.BooleanField(default=False)
    is_olympiad = models.BooleanField("Олимпиадный предмет", default=False)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class School(models.Model):
    name = models.CharField(max_length=200, unique=True)
    description = models.TextField(blank=True)
    website = models.URLField(blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class CourseDuration(models.Model):
    name = models.CharField("Название", max_length=100, unique=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Срок курса"
        verbose_name_plural = "Сроки курсов"

    def __str__(self):
        return self.name


class Course(models.Model):
    school = models.ForeignKey(School, on_delete=models.CASCADE, related_name="courses")
    title = models.CharField(max_length=200)
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name="courses")
    description = models.TextField(blank=True)
    link = models.URLField(blank=True)
    duration = models.ForeignKey(CourseDuration, verbose_name="Срок курса", null=True, blank=True,
                                 on_delete=models.PROTECT, related_name="courses")
    available_to_alternative = models.BooleanField(
        "Доступен альтернативному треку",
        default=False,
    )

    class Meta:
        unique_together = ("school", "title")
        ordering = ["school__name", "title"]

    def __str__(self):
        return f"{self.school.name} — {self.title}"


class CourseSelection(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="course_selections")
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="selections")
    motivation = models.TextField(help_text="Почему ты выбрал этот курс/направление?")
    need_tutor = models.BooleanField(default=False, help_text="Нужен куратор")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "course")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user} → {self.course}"


class SubjectPreparation(models.Model):
    """Legacy study-plan records retained for historical data and rollback."""

    class Method(models.TextChoices):
        INDEPENDENT = "independent", "Самостоятельно"
        COURSES = "courses", "На курсах"
        NOT_STARTED = "not_started", "Не начал"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="subject_preparations")
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name="preparations")
    method = models.CharField(max_length=16, choices=Method.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "subject"], name="unique_subject_preparation_per_user"),
        ]


class CourseSelectionEvent(models.Model):
    class Action(models.TextChoices):
        ADDED = "added", "Добавление"
        UPDATED = "updated", "Изменение"
        REPLACED = "replaced", "Замена"
        REMOVED = "removed", "Снятие"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="course_selection_events")
    actor = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    actor_name = models.CharField(max_length=255)
    by_staff = models.BooleanField()
    action = models.CharField(max_length=8, choices=Action.choices)
    previous_course = models.CharField(max_length=403, blank=True)
    new_course = models.CharField(max_length=403, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    @classmethod
    def record(cls, user, actor, previous_course, new_course, *, by_staff=False):
        if previous_course is None:
            action = cls.Action.ADDED
        elif new_course is None:
            action = cls.Action.REMOVED
        elif previous_course.pk != new_course.pk:
            action = cls.Action.REPLACED
        else:
            action = cls.Action.UPDATED
        cls.objects.create(
            user=user,
            actor=actor,
            actor_name=actor.get_full_name() or actor.get_username(),
            by_staff=by_staff,
            action=action,
            previous_course=str(previous_course) if previous_course else "",
            new_course=str(new_course) if new_course else "",
        )


class UniversityPriority(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="uni_priorities")
    university = models.CharField(max_length=200)
    city = models.CharField("Город", max_length=120, blank=True)
    specialty = models.CharField("Специальность/направление", max_length=200, blank=True)
    is_targeted = models.BooleanField("Целевое обучение", default=False)
    subjects = models.ManyToManyField(Subject, verbose_name="Предметы для специальности", blank=True)

    priority = models.PositiveIntegerField(help_text="1 — самый высокий приоритет")
    notes = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["priority"]
        constraints = [
            models.UniqueConstraint(fields=["user", "priority"], name="unique_priority_per_user"),
            models.UniqueConstraint(
                fields=["user", "university", "specialty"],
                name="unique_uni_specialty_per_user",
            ),
        ]

    def __str__(self):
        return f"{self.user} → {self.university} / {self.specialty or 'без направления'} (#{self.priority})"



class AssessmentResult(models.Model):
    class Kind(models.TextChoices):
        PROBNIK = "probnik", _("Пробник")
        TEST = "test", _("Тестирование")
        OLYMPIAD = "olymp", _("Олимпиада")
        FINAL_ESSAY = "essay", _("Итоговое сочинение")
        OTHER = "other", _("Другое")

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="assessments")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name="assessments")
    title = models.CharField(max_length=200, help_text="Например: Пробник ЕГЭ от … / Тур олимпиады …")
    date = models.DateField()
    score = models.FloatField(null=True, blank=True)
    max_score = models.FloatField(null=True, blank=True)
    place = models.CharField(max_length=200, blank=True, help_text="Место/уровень/организатор")
    notes = models.TextField(blank=True)
    attachment = models.FileField(upload_to="assessments/%Y/%m/", blank=True)

    class Meta:
        ordering = ["-date", "-id"]

    @property
    def percent(self):
        if self.score is not None and self.max_score:
            try:
                return round((self.score / self.max_score) * 100, 1)
            except ZeroDivisionError:
                return None
        return None

    def __str__(self):
        return f"{self.get_kind_display()} {self.subject} — {self.title}"


class ProgressTrackerFile(models.Model):
    file = models.FileField(upload_to="progress_trackers/")
    title = models.CharField(max_length=255, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Файл трекера прогресса"
        verbose_name_plural = "Файл трекера прогресса"

    def __str__(self):
        return self.title or f"Трекер (обновлён: {self.updated_at:%d.%m.%Y})"


class PreparationDirection(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="preparation_directions")
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT)
    not_started = models.BooleanField(default=False)
    independently = models.BooleanField(default=False)
    with_tutor_or_school = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Направление подготовки"
        verbose_name_plural = "Направления подготовки"
        ordering = ["subject__name"]
        constraints = [
            models.UniqueConstraint(fields=["user", "subject"], name="unique_preparation_subject"),
            models.CheckConstraint(**{("condition" if VERSION >= (5, 1) else "check"): (models.Q(not_started=False) | models.Q(independently=False, with_tutor_or_school=False))}, name="preparation_methods_exclusive"),
        ]

    def __str__(self):
        return f"{self.user} — {self.title}"

    @property
    def title(self):
        return self.subject.name

    @property
    def has_answer(self):
        return self.not_started or self.independently or self.with_tutor_or_school


class CourseProgress(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="course_progress")
    course = models.ForeignKey(Course, on_delete=models.PROTECT, related_name="progress_records")
    period = models.CharField("Период", max_length=80)
    webinars = models.PositiveIntegerField("Вебинаров просмотрено")
    homework = models.PositiveIntegerField("Домашних заданий выполнено")
    accuracy = models.DecimalField("Верных ответов, %", max_digits=5, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(**{("condition" if VERSION >= (5, 1) else "check"): models.Q(accuracy__gte=0, accuracy__lte=100)}, name="course_progress_accuracy_range"),
        ]
