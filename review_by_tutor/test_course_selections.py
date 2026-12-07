from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from openpyxl import Workbook

from my_study.models import Course, CourseSelection, CourseSelectionEvent, School, Subject
from review_by_tutor.service_views import _append_study_sheets
from scholar_form.models import UserInfo


class StaffCourseSelectionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.editor = users.create_user(username="editor", is_staff=True)
        cls.editor.user_permissions.add(Permission.objects.get(
            content_type__app_label="my_study", codename="change_courseselection",
        ))
        cls.viewer = users.create_user(username="viewer", is_staff=True)
        cls.participant = users.create_user(username="participant")
        UserInfo.objects.create(user=cls.participant, status="ALTERNATIVE")
        school = School.objects.create(name="Школа")
        subject = Subject.objects.create(name="Математика", slug="math")
        cls.first = Course.objects.create(
            school=school, subject=subject, title="Первый курс", available_to_alternative=True,
        )
        cls.second = Course.objects.create(
            school=school, subject=subject, title="Второй курс", available_to_alternative=True,
        )
        cls.restricted = Course.objects.create(school=school, subject=subject, title="Основной трек")

    def setUp(self):
        self.client.force_login(self.editor)
        self.detail = reverse("staff_study_detail", args=[self.participant.pk])

    def url(self, action, selection=None, *, user=None):
        args = [(user or self.participant).pk]
        if selection:
            args.append(selection.pk)
        return reverse(f"staff_course_selection_{action}", args=args)

    def choice(self, course):
        return CourseSelection.objects.create(user=self.participant, course=course, motivation="Прежняя")

    def test_staff_adds_edits_replaces_and_removes_with_history(self):
        other = self.choice(self.restricted)
        self.assertContains(self.client.get(self.detail), self.url("add"))
        self.assertRedirects(self.client.post(self.url("add"), {
            "course": self.first.pk, "motivation": "Новая", "need_tutor": "on",
        }), self.detail)
        selection = CourseSelection.objects.get(user=self.participant, course=self.first)
        self.assertTrue(selection.need_tutor)
        for course in (self.first, self.second):
            self.assertRedirects(self.client.post(self.url("edit", selection), {
                "course": course.pk, "motivation": "Уточнённая",
            }), self.detail)
            selection.refresh_from_db()
            self.assertEqual(selection.course, course)
            self.assertEqual(selection.motivation, "Уточнённая")
            self.assertFalse(selection.need_tutor)

        removal = self.url("remove", selection)
        self.assertContains(self.client.get(removal), self.second.title)
        self.assertTrue(CourseSelection.objects.filter(pk=selection.pk).exists())
        self.assertContains(self.client.post(removal, {"course_id": self.first.pk}), self.second.title, status_code=409)
        self.assertRedirects(self.client.post(removal, {"course_id": self.second.pk}), self.detail)
        self.assertQuerySetEqual(self.participant.course_selections.all(), [other])
        events = self.participant.course_selection_events.all()
        self.assertEqual(list(events.values_list("action", "previous_course", "new_course")), [
            ("removed", str(self.second), ""),
            ("replaced", str(self.first), str(self.second)),
            ("updated", str(self.first), str(self.first)),
            ("added", "", str(self.first)),
        ])
        self.assertTrue(all(event.actor == self.editor and event.by_staff for event in events))
        page = self.client.get(self.detail)
        self.assertContains(page, "editor (сотрудник)")
        self.assertContains(page, "Снятие")
        workbook = Workbook()
        _append_study_sheets(workbook, [self.participant])
        rows = list(workbook["Дети и курсы"].values)
        self.assertEqual([row[10] for row in rows[1:]], [self.restricted.pk])

    def test_invalid_replacement_preserves_original_selection(self):
        selection = self.choice(self.first)
        self.choice(self.second)
        for course, error in (
            (self.second, "Этот курс уже выбран участником."),
            (self.restricted, "Этот курс недоступен участнику."),
        ):
            with self.subTest(course=course):
                response = self.client.post(self.url("edit", selection), {
                    "course": course.pk, "motivation": "Новая", "need_tutor": "on",
                })
                self.assertContains(response, error)
                selection.refresh_from_db()
                self.assertEqual(selection.course, self.first)
                self.assertEqual(selection.motivation, "Прежняя")
                self.assertFalse(selection.need_tutor)
        self.assertFalse(self.participant.course_selection_events.exists())

    def test_permissions_and_participant_scope(self):
        selection = self.choice(self.first)
        self.assertEqual(self.client.post(self.url("remove", selection, user=self.viewer)).status_code, 404)
        self.client.force_login(self.viewer)
        self.assertNotContains(self.client.get(self.detail), self.url("add"))
        for action in ("add", "edit", "remove"):
            with self.subTest(action=action):
                self.assertEqual(self.client.post(
                    self.url(action, selection if action != "add" else None),
                    {"course": self.second.pk, "motivation": "Новая"},
                ).status_code, 403)
        self.assertQuerySetEqual(self.participant.course_selections.all(), [selection])

    def test_participant_removal_records_history(self):
        selection = self.choice(self.first)
        self.client.force_login(self.participant)
        response = self.client.post(reverse("study:unselect_course", args=[self.first.pk]))
        self.assertRedirects(response, reverse("study:schools"))
        self.assertFalse(CourseSelection.objects.filter(pk=selection.pk).exists())
        event = self.participant.course_selection_events.get()
        self.assertEqual((event.action, event.actor, event.by_staff), ("removed", self.participant, False))
        self.client.force_login(self.editor)
        self.assertContains(self.client.get(self.detail), "participant (участник)")

    def test_removal_rolls_back_if_history_cannot_be_saved(self):
        selection = self.choice(self.first)
        with patch.object(CourseSelectionEvent, "record", side_effect=RuntimeError("history failed")):
            with self.assertRaisesMessage(RuntimeError, "history failed"):
                self.client.post(self.url("remove", selection), {"course_id": self.first.pk})
        self.assertTrue(CourseSelection.objects.filter(pk=selection.pk).exists())
