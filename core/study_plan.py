from collections import defaultdict
from datetime import timedelta
from math import isfinite

from django.db.models import Q

from my_study.models import AssessmentResult, CourseSelection, PreparationDirection, Subject
from review_by_tutor.models import InterviewResult


CHART_COLORS = (
    "#0d6efd", "#a14c00", "#157347", "#6f42c1", "#b02a37", "#087990",
    "#bd1692", "#495057", "#536400", "#3624a0", "#8d4023", "#1a5260",
)

INTERVIEW_MOCK_FIELDS = (
    "mock_ru", "mock_math_base", "mock_math_prof", "mock_phys", "mock_chem", "mock_bio",
    "mock_inf", "mock_geo", "mock_soc", "mock_lit", "mock_hist", "mock_lang",
)


def study_plan_subjects(profile):
    return Subject.objects.filter(is_olympiad=False).filter(
        Q(pk__in=profile.planned_exams.values("pk"))
        | Q(pk__in=CourseSelection.objects.filter(user_id=profile.user_id).values("course__subject_id"))
        | Q(pk__in=PreparationDirection.objects.filter(user_id=profile.user_id).values("subject_id"))
    )


def available_study_plan_subjects(profile):
    return Subject.objects.filter(is_olympiad=False).exclude(pk__in=study_plan_subjects(profile).values("pk"))


def subject_preparation_rows(profile):
    course_selections = CourseSelection.objects.filter(user_id=profile.user_id).select_related(
        "course__school",
    ).order_by("course__school__name", "course__title")
    courses_by_subject = defaultdict(list)
    for selection in course_selections:
        courses_by_subject[selection.course.subject_id].append(selection.course)

    directions = {row.subject_id: row for row in PreparationDirection.objects.filter(user_id=profile.user_id)}
    rows = []
    for subject in study_plan_subjects(profile):
        courses = courses_by_subject[subject.pk]
        direction = directions.get(subject.pk)
        rows.append({
            "subject": subject,
            "courses": courses,
            "independently": direction and direction.independently,
            "with_tutor_or_school": direction and direction.with_tutor_or_school,
            "not_started": direction and direction.not_started and not courses,
        })
    return rows


def assessment_mock_results(user_id):
    return list(
        AssessmentResult.objects.filter(user_id=user_id, kind=AssessmentResult.Kind.PROBNIK)
        .select_related("subject").order_by("date", "id")
    )


def interview_mock_results(user_id):
    scores = InterviewResult.objects.filter(interview__user_id=user_id).values(*INTERVIEW_MOCK_FIELDS).first()
    if not scores:
        return []
    return [
        (InterviewResult._meta.get_field(field).verbose_name.removeprefix("Пробник ЕГЭ — "), score)
        for field, score in scores.items()
        if score is not None
    ]


def mock_score_on_100_scale(result):
    if result.score is None or not isfinite(result.score):
        return None
    if result.max_score is None:
        return result.score if 0 <= result.score <= 100 else None
    if not isfinite(result.max_score) or result.max_score <= 0 or not 0 <= result.score <= result.max_score:
        return None
    return result.percent


def mock_progress_chart(results):
    by_subject = defaultdict(list)
    for result in results:
        score = mock_score_on_100_scale(result)
        if score is not None:
            by_subject[result.subject].append((result.date, score))
    if not by_subject:
        return None

    dates = {date for scores in by_subject.values() for date, score in scores}
    first_date = min(dates)
    duration = (max(dates) - first_date).days
    intervals = min(4, duration)
    label_dates = [
        first_date + timedelta(days=round(index * duration / intervals))
        for index in range(intervals + 1)
    ] if intervals else [first_date]

    def x_position(date):
        return round(54 + 608 * (date - first_date).days / duration, 1) if duration else 358

    series = []
    for index, (subject, scores) in enumerate(sorted(by_subject.items(), key=lambda item: item[0].name)):
        points = [
            {"x": x_position(date), "y": round(220 - 2 * score, 1), "date": date, "score": score}
            for date, score in scores
        ]
        series.append({
            "subject": subject,
            "color": CHART_COLORS[index % len(CHART_COLORS)],
            "points": points,
            "line": " ".join(f"{point['x']},{point['y']}" for point in points),
        })

    return {
        "scores": [(score, 220 - 2 * score) for score in range(0, 101, 25)],
        "dates": [(date, x_position(date)) for date in label_dates],
        "series": series,
    }
