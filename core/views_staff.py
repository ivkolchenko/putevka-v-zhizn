from django.apps import apps
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe
from django.views.generic import TemplateView

from config import BASE_URL
from core.forms_staff import (
    CourseProgressForm,
    StudyPlanNoteForm,
    SendNotificationForm,
    SetVideoScoreForm,
    StudyPlanAddSubjectForm,
    SubjectPreparationForm,
    UploadStaffDocForm,
)
from core.models import UserNotification, Notification
from core.study_plan import (
    assessment_mock_results,
    available_study_plan_subjects,
    interview_mock_results,
    mock_progress_chart,
    study_plan_subjects,
    subject_preparation_rows,
)
from documents.models import Document
from my_study.models import CourseProgress, CourseSelection, PreparationDirection
from surveys_builder.models import SurveyAnswer, SurveyResponse
from surveys_builder.services import answer_display
from review_by_tutor.forms import StatusChangeForm, ProfileChangeForm, SelectionStepUpdateForm
from scholar_form.models import UserInfo, StaffNote

User = get_user_model()


@method_decorator(staff_member_required, name="dispatch")
class StaffScholarDossierView(TemplateView):
    template_name = "staff/scholar_dossier.html"

    def _get_model_safe(self, app_label, model_name):
        try:
            return apps.get_model(app_label, model_name)
        except Exception:
            return None

    def get_context_data(self, **kwargs):
        global notifs_page
        ctx = super().get_context_data(**kwargs)
        user_id = kwargs["user_id"]

        User = apps.get_model("auth", "User")
        user = get_object_or_404(
            User.objects.select_related("user_info", "scholar_video", "telegram_account", "motivation_letter"),
            pk=user_id
        )

        Document = self._get_model_safe("documents", "Document")
        UserNotification = self._get_model_safe("core", "UserNotification") or self._get_model_safe("notifications",
                                                                                                    "UserNotification")

        uinfo = UserInfo.objects.get_or_create(user=user)[0]
        video = getattr(user, "scholar_video", None)
        ml = getattr(user, "motivation_letter", None)

        favorite_notes = (StaffNote.objects
                          .select_related("author")
                          .filter(target_user=user, is_favorite=True)
                          .order_by("-created_at")[:5])

        video_score = getattr(video, "score", None) if video else None
        ml_score = getattr(ml, "admin_score", None) if ml else None

        status_form = StatusChangeForm(instance=uinfo)
        profile_form = ProfileChangeForm(instance=uinfo)

        questionnaire_done = bool(getattr(uinfo, "is_done", False))

        video_exists = video is not None
        video_needs_review = bool(
            video_exists and not getattr(video, "score", None) and not getattr(video, "review", ""))

        ml_exists = ml is not None
        ml_needs_review = bool(
            ml_exists
            and ml.status == ml.Status.SUBMITTED
            and ml.admin_score is None
            and not (ml.admin_rating or "").strip()
        )

        documents_qs = Document.objects.filter(user=user, is_deleted=False).order_by("-uploaded_at") if Document else []

        unseen_notifs_count = 0
        recent_notifs = []
        if UserNotification:
            try:
                notifs_qs = (UserNotification.objects
                             .select_related("notification")
                             .filter(recipient=user)
                             .order_by("-notification__created_at"))

                unseen_notifs_count = notifs_qs.filter(is_seen=False).count()

                paginator = Paginator(notifs_qs, 5)
                page_number = self.request.GET.get("page") or 1
                notifs_page = paginator.get_page(page_number)
            except Exception:
                notifs_page = None
                unseen_notifs_count = 0

        candidates = [
            getattr(user, "last_login", None),
            getattr(uinfo, "updated_at", None) if uinfo else None,
            getattr(video, "updated_at", None) if video else None,
            getattr(ml, "updated_at", None) if ml else None,
            getattr(ml, "submitted_at", None) if ml else None,
        ]
        if Document and hasattr(Document, "uploaded_at"):
            latest_doc = documents_qs[:1].first() if hasattr(documents_qs, "first") else None
            candidates.append(getattr(latest_doc, "uploaded_at", None))
        if notifs_page and notifs_page.object_list:
            first_un = notifs_page.object_list[0]
            candidates.append(getattr(first_un.notification, "created_at", None))

        last_action = max([d for d in candidates if d], default=None)

        from .forms import SendNotificationForm
        notif_form = SendNotificationForm()

        ctx.update({
            'user_obj': user,
            "summary": {
                "questionnaire_done": questionnaire_done,
                "video_exists": video_exists,
                "video_needs_review": video_needs_review,
                "ml_exists": ml_exists,
                "ml_needs_review": ml_needs_review,
                "unseen_notifs_count": unseen_notifs_count,
                "last_action": last_action,
                "video_score": video_score,
                "ml_score": ml_score,
            },
            "documents": documents_qs[:5],
            "notif_form": notif_form,
            "notifs_page": notifs_page,
            'active': 'dossier',
            "status_form": status_form,
            "profile_form": profile_form,
            "selection_step_form": SelectionStepUpdateForm(
                instance=user.user_info
            ),
            "favorite_notes": favorite_notes,
        })
        return ctx


@never_cache
@staff_member_required
@require_safe
def staff_scholar_study_plan(request, user_id):
    profile = get_object_or_404(
        UserInfo.objects.select_related("user__telegram_account"),
        user_id=user_id,
        status="SCHOLAR",
    )
    user_obj = profile.user
    first_name = profile.first_name.strip() or user_obj.first_name.strip()
    last_name = profile.last_name.strip() or user_obj.last_name.strip()
    full_name = " ".join(filter(None, (last_name, first_name, profile.middle_name.strip())))
    telegram_account = getattr(user_obj, "telegram_account", None)
    telegram_username = (telegram_account.username or "").strip() if telegram_account else ""
    tab = request.GET.get("tab")
    if tab not in ("subjects", "mocks", "surveys", "emotion", "questions"):
        tab = "overview"

    context = {
        "user_obj": user_obj,
        "profile": profile,
        "full_name": full_name or user_obj.username,
        "initials": (first_name[:1] + last_name[:1]).upper(),
        "email": user_obj.email or profile.email,
        "telegram_username": telegram_username,
        "tab": tab,
    }
    if tab in ("overview", "subjects"):
        context["subject_rows"] = subject_preparation_rows(profile)
    if tab == "subjects":
        available_subjects = available_study_plan_subjects(profile)
        if available_subjects.exists():
            context["add_subject_form"] = StudyPlanAddSubjectForm(available_subjects=available_subjects)
        context["progress_rows"] = CourseProgress.objects.filter(user_id=user_id).select_related("course__school")
        progress_form = CourseProgressForm(user_id=user_id)
        if progress_form.fields["course"].queryset.exists():
            context["progress_form"] = progress_form
    if tab in ("overview", "mocks"):
        results = assessment_mock_results(user_id)
        context["mock_results"] = results
        context["mock_chart"] = mock_progress_chart(results)
        context["interview_mock_results"] = interview_mock_results(user_id)

    if tab in ("overview", "surveys", "emotion"):
        responses = SurveyResponse.objects.filter(
            assignment__user_id=user_id, status=SurveyResponse.Status.SUBMITTED,
        ).select_related("assignment__survey").order_by("-submitted_at", "-pk")
        visible = responses.filter(assignment__hidden_in_study_plan=False)
        if tab in ("overview", "surveys"):
            context["completed_surveys"] = visible[:3] if tab == "overview" else responses
        if tab in ("overview", "emotion"):
            answers = SurveyAnswer.objects.filter(response__in=visible).filter(
                Q(question__show_in_wellbeing=True)
                | Q(question__block__title__iexact="Эмоциональное состояние")
                | Q(question__block__repeat_source__title__iexact="Эмоциональное состояние")
            ).select_related("response__assignment__survey", "question__block").prefetch_related(
                "question__options",
            ).order_by("-response__submitted_at", "response_id", "question__position", "pk")
            context["wellbeing_answers"] = [
                (answer, answer_display(answer.question, answer.value))
                for answer in (answers[:3] if tab == "overview" else answers)
            ]
    if tab in ("overview", "emotion", "questions"):
        notes = StaffNote.objects.filter(target_user_id=user_id).select_related("author", "responsible")
        wellbeing_notes = notes.filter(kind=StaffNote.Kind.WELLBEING)
        other_notes = notes.exclude(kind=StaffNote.Kind.WELLBEING)
        if tab in ("overview", "emotion"):
            context["wellbeing_notes"] = wellbeing_notes[:3] if tab == "overview" else wellbeing_notes
        if tab in ("overview", "questions"):
            context["study_notes"] = other_notes[:3] if tab == "overview" else other_notes
        if tab in ("emotion", "questions"):
            context["note_form"] = StudyPlanNoteForm(wellbeing=tab == "emotion", initial={"responsible": request.user})
    return render(request, "staff/scholar_study_plan.html", context)


@never_cache
@staff_member_required
@require_POST
def staff_scholar_add_study_plan_subject(request, user_id):
    profile = get_object_or_404(UserInfo, user_id=user_id, status="SCHOLAR")
    form = StudyPlanAddSubjectForm(request.POST, available_subjects=available_study_plan_subjects(profile))
    if form.is_valid():
        subject = form.cleaned_data["subject"]
        profile.planned_exams.add(subject)
        messages.success(request, f"Предмет «{subject.name}» добавлен в учебный план.")
    else:
        messages.warning(request, "Выберите предмет из списка доступных.")

    url = reverse("staff_scholar_study_plan", args=[user_id])
    return redirect(f"{url}?tab=subjects#study-plan-subjects")


@never_cache
@staff_member_required
@require_POST
def staff_scholar_update_preparation(request, user_id, subject_id):
    profile = get_object_or_404(UserInfo, user_id=user_id, status="SCHOLAR")
    subject = get_object_or_404(study_plan_subjects(profile), pk=subject_id)
    has_courses = CourseSelection.objects.filter(user_id=user_id, course__subject=subject).exists()
    form = SubjectPreparationForm(request.POST, has_courses=has_courses)
    if form.is_valid():
        PreparationDirection.objects.update_or_create(
            user_id=user_id, subject=subject, defaults=form.cleaned_data,
        )
        messages.success(request, f"Способ подготовки по предмету «{subject.name}» сохранён.")
    else:
        messages.warning(request, "«Ещё не начал» нельзя сочетать с курсом или другим способом подготовки.")

    url = reverse("staff_scholar_study_plan", args=[user_id])
    if request.POST.get("tab") == "subjects":
        url += "?tab=subjects"
    return redirect(f"{url}#study-plan-subjects")


@staff_member_required
@require_POST
def staff_scholar_study_plan_update(request, user_id, section):
    get_object_or_404(UserInfo, user_id=user_id, status="SCHOLAR")
    if section == "surveys":
        response_id = request.POST.get("response_id", "")
        visibility = request.POST.get("visibility")
        if not response_id.isascii() or not response_id.isdecimal() or len(response_id) > 19 or visibility not in ("show", "hide"):
            raise Http404
        response = get_object_or_404(
            SurveyResponse.objects.select_related("assignment"), pk=response_id,
            assignment__user_id=user_id, status=SurveyResponse.Status.SUBMITTED,
        )
        assignment = response.assignment
        assignment.hidden_in_study_plan = visibility == "hide"
        assignment.save(update_fields=["hidden_in_study_plan"])
        messages.success(request, "Показ опроса в профиле обновлён.")
    elif section == "subjects":
        form = CourseProgressForm(request.POST, user_id=user_id)
        if form.is_valid():
            record = form.save(commit=False)
            record.user_id = user_id
            record.save()
            messages.success(request, "Успеваемость добавлена.")
        else:
            messages.error(request, form.errors.as_text())
    elif section in ("emotion", "questions"):
        form = StudyPlanNoteForm(request.POST, wellbeing=section == "emotion")
        if form.is_valid():
            note = form.save(commit=False)
            note.target_user_id, note.author = user_id, request.user
            note.save()
            messages.success(request, "Запись добавлена.")
        else:
            messages.error(request, form.errors.as_text())
    else:
        raise Http404
    return redirect(f"{reverse('staff_scholar_study_plan', args=[user_id])}?tab={section}")


@staff_member_required
def staff_scholar_action(request, user_id: int):
    user = get_object_or_404(User.objects.select_related("scholar_video"), pk=user_id)

    if request.method != "POST":
        return HttpResponseForbidden("POST only")

    action = request.POST.get("action")

    if action == "set_video_score":
        form = SetVideoScoreForm(request.POST)
        if form.is_valid():
            video = getattr(user, "scholar_video", None)
            if not video:
                messages.error(request, "У пользователя нет видеовизитки.")
            else:
                score = form.cleaned_data.get("score")
                review = form.cleaned_data.get("review", "")
                video.score = score if score is not None else None
                video.review = review
                video.save(update_fields=["score", "review", "updated_at"])
                messages.success(request, "Оценка/отзыв по видео сохранены.")
        else:
            messages.error(request, "Исправьте ошибки в форме оценки видео.")

    elif action == "send_notification":
        form = SendNotificationForm(request.POST)
        if form.is_valid():
            msg = form.cleaned_data["message"]
            notif = Notification.objects.create(
                message=msg,
                sender=request.user
            )
            UserNotification.objects.create(notification=notif, recipient=user)
            messages.success(request, "Оповещение создано и назначено пользователю.")
        else:
            messages.error(request, "Проверьте текст сообщения.")

    elif action == "upload_staff_doc":
        form = UploadStaffDocForm(request.POST, request.FILES)
        if form.is_valid():
            doc = Document(
                user=user,
                file=form.cleaned_data["file"],
                caption=form.cleaned_data["caption"],
                status=form.cleaned_data["status"],
                uploaded_by_staff=True,
            )
            doc.save()
            messages.success(request, "Документ загружен.")
        else:
            messages.error(request, "Не удалось загрузить документ. Проверьте поля.")

    elif action == "change_status":
        uinfo, _ = UserInfo.objects.get_or_create(user=user)
        form = StatusChangeForm(request.POST, instance=uinfo)
        if form.is_valid():
            u = form.save()
            new = u.get_status_display()
            messages.success(request, f"Статус обновлён: «{new}».")
        else:
            messages.error(request, "Не удалось обновить статус. Проверьте данные.")

    elif action == "change_profile":
        uinfo, _ = UserInfo.objects.get_or_create(user=user)
        form = ProfileChangeForm(request.POST, instance=uinfo)
        if form.is_valid():
            u = form.save()
            new = u.get_internal_study_profile_display()
            messages.success(request, f"Статус обновлён: «{new}».")
        else:
            messages.error(request, "Не удалось обновить профиль. Проверьте данные.")


    elif action == "change_selection_step":
        uinfo = user.user_info
        old_step = uinfo.selection_step
        form = SelectionStepUpdateForm(request.POST, instance=uinfo)
        if form.is_valid():
            updated_obj = form.save(commit=False)
            new_step = updated_obj.selection_step
            send_url = BASE_URL
            if new_step == "test":
                send_url += "/form/testing"

            updated_obj.save()
            if old_step != new_step:
                notif = Notification.objects.create(
                    message=f"Теперь ты на этапе отбора: {uinfo.get_selection_step_display()}, проверь свой кабинет {send_url}",
                    sender=request.user
                )
                UserNotification.objects.create(
                    notification=notif,
                    recipient=user
                )
            messages.success(request, "Этап отбора обновлён.")
        else:
            messages.error(request, "Ошибка обновления этапа.")
        return redirect(request.META.get("HTTP_REFERER", "/"))
    else:
        messages.error(request, "Неизвестное действие.")

    return redirect(reverse("staff_scholar_dossier", args=[user_id]))
