from datetime import date

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from core.models import TelegramAccount
from my_study.models import AssessmentResult, Course, CourseSelection, School, Subject, PreparationDirection, CourseProgress
from review_by_tutor.models import Interview, InterviewResult
from scholar_form.models import StaffNote, UserInfo
from surveys_builder.models import QuestionBlock, QuestionsBuilder, SurveyAnswer, SurveyAssignment, SurveyResponse, SurveysBuilder
from surveys_builder.selectors import filter_students, preparation_subjects


class StaffScholarStudyPlanTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.staff = users.create_user(username="study-plan-staff", is_staff=True)
        cls.scholar = users.create_user(username="study-plan-scholar", email="scholar@example.test")
        UserInfo.objects.create(
            user=cls.scholar,
            status="SCHOLAR",
            last_name="Иванова",
            first_name="Мария",
            middle_name="Сергеевна",
            next_year_class_digit=11,
            school_name="Гимназия № 7",
            city="Казань",
            phone="+79000000011",
        )
        TelegramAccount.objects.create(user=cls.scholar, username="study_plan_scholar")

    def setUp(self):
        self.url = reverse("staff_scholar_study_plan", args=[self.scholar.pk])

    def test_staff_can_open_overview_from_dossier(self):
        self.client.force_login(self.staff)
        dossier_url = reverse("staff_scholar_dossier", args=[self.scholar.pk])
        self.assertContains(self.client.get(dossier_url), f'href="{self.url}"')

        response = self.client.get(self.url)
        self.assertTemplateUsed(response, "staff/scholar_study_plan.html")
        for value in (
            "Обзор",
            "Личные данные",
            "Иванова Мария Сергеевна",
            "11 класс",
            "Гимназия № 7",
            "Казань",
            "+79000000011",
            "scholar@example.test",
            "@study_plan_scholar",
            f'href="{dossier_url}"',
        ):
            with self.subTest(value=value):
                self.assertContains(response, value)
        self.assertIn("no-store", response.headers["Cache-Control"])

    def test_scholar_cannot_open_overview(self):
        self.client.force_login(self.scholar)
        self.assertRedirects(
            self.client.get(self.url),
            f"{reverse('admin:login')}?next={self.url}",
            fetch_redirect_response=False,
        )

    def test_staff_cannot_open_overview_for_users_without_scholar_status(self):
        self.client.force_login(self.staff)
        user = get_user_model().objects.create_user(username="study-plan-unassigned")
        url = reverse("staff_scholar_study_plan", args=[user.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertFalse(UserInfo.objects.filter(user=user).exists())

        UserInfo.objects.create(user=user, status="CANDIDATE")
        self.assertEqual(self.client.get(url).status_code, 404)
        dossier_url = reverse("staff_scholar_dossier", args=[user.pk])
        self.assertNotContains(self.client.get(dossier_url), f'href="{url}"')

    def test_overview_handles_incomplete_profiles(self):
        self.client.force_login(self.staff)
        user = get_user_model().objects.create_user(username="study-plan-incomplete", first_name="Олег")
        UserInfo.objects.create(user=user, status="SCHOLAR", email="profile@example.test")

        response = self.client.get(reverse("staff_scholar_study_plan", args=[user.pk]))
        self.assertContains(response, "Олег")
        self.assertContains(response, "profile@example.test")
        self.assertContains(response, "—")
        self.assertNotContains(response, "None")

    def test_overview_rejects_post(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post(self.url).status_code, 405)

    def test_staff_can_add_catalog_subject_to_planned_exams_from_subjects_tab(self):
        physics = Subject.objects.create(name="Физика", slug="physics")
        math = Subject.objects.create(name="Математика", slug="math")
        chemistry = Subject.objects.create(name="Химия", slug="chemistry")
        profile = self.scholar.user_info
        profile.planned_exams.add(physics)
        school = School.objects.create(name="Онлайн-школа")
        course = Course.objects.create(subject=math, school=school, title="Математика ЕГЭ")
        CourseSelection.objects.create(user=self.scholar, course=course)
        self.client.force_login(self.staff)

        subjects_url = f"{self.url}?tab=subjects"
        add_url = reverse("staff_scholar_add_study_plan_subject", args=[self.scholar.pk])
        overview = self.client.get(self.url)
        self.assertNotContains(overview, "Добавить предмет")
        self.assertNotContains(overview, "Химия")
        subjects = self.client.get(subjects_url)
        self.assertContains(subjects, "Добавить предмет")
        self.assertContains(subjects, f'action="{add_url}"')
        self.assertContains(subjects, f'<option value="{chemistry.pk}">Химия</option>', html=True)
        self.assertNotContains(subjects, f'<option value="{physics.pk}">Физика</option>', html=True)
        self.assertNotContains(subjects, f'<option value="{math.pk}">Математика</option>', html=True)

        response = self.client.post(add_url, {"subject": chemistry.pk}, follow=True)
        self.assertRedirects(response, f"{subjects_url}#study-plan-subjects")
        self.assertContains(response, '<h3 class="h6 mb-0">Химия</h3>', html=True)
        self.assertContains(response, "Нет доступных предметов для добавления.")
        self.assertContains(self.client.get(self.url), "Химия")
        self.assertCountEqual(profile.planned_exams.all(), [physics, chemistry])
        self.assertFalse(PreparationDirection.objects.exists())

    def test_add_subject_requires_staff_post_csrf_and_an_available_catalog_subject(self):
        subject = Subject.objects.create(name="Физика", slug="physics")
        profile = self.scholar.user_info
        add_url = reverse("staff_scholar_add_study_plan_subject", args=[self.scholar.pk])

        self.client.force_login(self.scholar)
        self.assertEqual(self.client.post(add_url, {"subject": subject.pk}).status_code, 302)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.staff)
        self.assertEqual(csrf_client.post(add_url, {"subject": subject.pk}).status_code, 403)
        self.assertFalse(profile.planned_exams.exists())

        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(add_url).status_code, 405)
        response = self.client.post(add_url, {"subject": subject.pk + 1}, follow=True)
        self.assertContains(response, "Выберите предмет из списка доступных.")
        self.assertFalse(profile.planned_exams.exists())

        profile.planned_exams.add(subject)
        response = self.client.post(add_url, {"subject": subject.pk}, follow=True)
        self.assertContains(response, "Выберите предмет из списка доступных.")
        self.assertEqual(profile.planned_exams.count(), 1)

        profile.status = "CANDIDATE"
        profile.save(update_fields=["status"])
        self.assertEqual(self.client.post(add_url, {"subject": subject.pk}).status_code, 404)

    def test_staff_can_change_preparation_for_planned_exams_and_selected_courses(self):
        physics = Subject.objects.create(name="Физика", slug="physics")
        math = Subject.objects.create(name="Математика", slug="math")
        self.scholar.user_info.planned_exams.add(physics)
        school = School.objects.create(name="Онлайн-школа")
        course = Course.objects.create(subject=math, school=school, title="Математика ЕГЭ")
        selection = CourseSelection.objects.create(user=self.scholar, course=course)
        self.client.force_login(self.staff)

        subjects_url = f"{self.url}?tab=subjects"
        response = self.client.get(subjects_url)
        self.assertContains(response, "Физика")
        self.assertContains(response, "Онлайн-школа · Математика ЕГЭ")
        self.assertFalse(PreparationDirection.objects.exists())

        update = reverse("staff_scholar_update_preparation", args=[self.scholar.pk, physics.pk])
        response = self.client.post(update, {"with_tutor_or_school": "on", "tab": "subjects"})
        self.assertRedirects(response, f"{subjects_url}#study-plan-subjects")
        self.assertTrue(PreparationDirection.objects.get(user=self.scholar, subject=physics).with_tutor_or_school)
        self.assertEqual(preparation_subjects([self.scholar.pk])[self.scholar.pk], sorted([math.pk, physics.pk]))
        users = get_user_model().objects.filter(pk=self.scholar.pk)
        self.assertTrue(filter_students(users, {"preparation_methods": ["with_tutor_or_school"]}).exists())

        update = reverse("staff_scholar_update_preparation", args=[self.scholar.pk, math.pk])
        response = self.client.post(update, {"not_started": "on"}, follow=True)
        self.assertContains(response, "нельзя сочетать с курсом")
        self.assertFalse(PreparationDirection.objects.filter(user=self.scholar, subject=math).exists())
        self.assertTrue(CourseSelection.objects.filter(pk=selection.pk).exists())

    def test_preparation_update_validates_account_subject_and_method(self):
        subject = Subject.objects.create(name="Химия", slug="chemistry")
        self.scholar.user_info.planned_exams.add(subject)
        other = get_user_model().objects.create_user(username="other-scholar")
        UserInfo.objects.create(user=other, status="SCHOLAR")
        own_url = reverse("staff_scholar_update_preparation", args=[self.scholar.pk, subject.pk])
        other_url = reverse("staff_scholar_update_preparation", args=[other.pk, subject.pk])

        self.client.force_login(self.scholar)
        self.assertEqual(self.client.post(own_url, {"method": "courses"}).status_code, 302)
        self.assertFalse(PreparationDirection.objects.exists())

        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(own_url).status_code, 405)
        self.assertEqual(self.client.post(other_url, {"method": "courses"}).status_code, 404)
        response = self.client.post(own_url, {"not_started": "on", "independently": "on"}, follow=True)
        self.assertContains(response, "нельзя сочетать с курсом")

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.staff)
        self.assertEqual(csrf_client.post(own_url, {"method": "courses"}).status_code, 403)
        self.assertFalse(PreparationDirection.objects.exists())

    def test_chart_uses_only_scholars_dated_mock_results_with_scores(self):
        physics = Subject.objects.create(name="Физика", slug="physics")
        math = Subject.objects.create(name="Математика", slug="math")
        other = get_user_model().objects.create_user(username="other-results")
        for user, kind, day, title, score, maximum in (
            (self.scholar, AssessmentResult.Kind.PROBNIK, 1, "Первый пробник", 0, None),
            (self.scholar, AssessmentResult.Kind.PROBNIK, 2, "Второй пробник", 32, 40),
            (self.scholar, AssessmentResult.Kind.PROBNIK, 3, "Ожидается оценка", None, None),
            (self.scholar, AssessmentResult.Kind.TEST, 4, "Обычный тест", 95, 100),
            (other, AssessmentResult.Kind.PROBNIK, 5, "Результат другого ученика", 60, 100),
        ):
            AssessmentResult.objects.create(
                user=user, subject=physics, kind=kind, date=date(2026, 11, day),
                title=title, score=score, max_score=maximum,
            )
        AssessmentResult.objects.create(
            user=self.scholar, subject=math, kind=AssessmentResult.Kind.PROBNIK,
            date=date(2026, 11, 2), title="Пробник по математике", score=65,
        )
        self.client.force_login(self.staff)

        overview = self.client.get(self.url)
        self.assertContains(overview, 'points="54.0,220.0 662.0,60.0"')
        self.assertContains(overview, "Физика · 01.11.2026 · 0 из 100")
        self.assertContains(overview, "Физика · 02.11.2026 · 80 из 100")
        self.assertContains(overview, "Математика · 02.11.2026 · 65 из 100")
        response = self.client.get(f"{self.url}?tab=mocks")
        self.assertContains(response, "Второй пробник")
        self.assertContains(response, "32 / 40")
        self.assertContains(response, "Ожидается оценка")
        self.assertNotContains(response, "Обычный тест")
        self.assertNotContains(response, "Результат другого ученика")

    def test_interview_mock_score_is_listed_without_an_exam_date(self):
        interview = Interview.objects.create(user=self.scholar)
        InterviewResult.objects.create(interview=interview, mock_ru=77)
        self.client.force_login(self.staff)

        response = self.client.get(f"{self.url}?tab=mocks")
        self.assertContains(response, "Пока нет результатов пробников с датами.")
        self.assertContains(response, "Баллы, указанные на собеседовании")
        self.assertContains(response, '<dd class="mb-0">77</dd>', html=True)
        self.assertNotContains(response, "<svg")

    def test_completed_surveys_and_emotion_follow_profile_visibility(self):
        survey = SurveysBuilder.objects.create(title="Отчёт за декабрь")
        block = QuestionBlock.objects.create(survey=survey, title="Эмоциональное состояние")
        question = QuestionsBuilder.objects.create(survey=survey, block=block, title="Как дела?")
        assignment = SurveyAssignment.objects.create(survey=survey, user=self.scholar)
        response = SurveyResponse.objects.create(assignment=assignment, status=SurveyResponse.Status.SUBMITTED)
        SurveyAnswer.objects.create(response=response, question=question, value="Нужна поддержка")
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(self.url), survey.title)
        self.assertContains(self.client.get(f"{self.url}?tab=emotion"), "Нужна поддержка")
        update = reverse("staff_scholar_study_plan_update", args=[self.scholar.pk, "surveys"])
        self.assertRedirects(self.client.post(update, {"response_id": response.pk, "visibility": "hide"}),
                             f"{self.url}?tab=surveys")
        self.assertContains(self.client.get(f"{self.url}?tab=surveys"), "Скрыт в профиле")
        self.assertNotContains(self.client.get(self.url), survey.title)
        self.assertNotContains(self.client.get(f"{self.url}?tab=emotion"), "Нужна поддержка")
        self.client.post(update, {"response_id": response.pk, "visibility": "show"})
        self.assertContains(self.client.get(f"{self.url}?tab=emotion"), "Нужна поддержка")

    def test_record_progress_and_staff_notes(self):
        self.client.force_login(self.staff)
        update = lambda section: reverse("staff_scholar_study_plan_update", args=[self.scholar.pk, section])
        subject = Subject.objects.create(name="Физика", slug="physics")
        school = School.objects.create(name="Школа")
        course = Course.objects.create(subject=subject, school=school, title="Физика ЕГЭ")
        form_data = {"course": course.pk, "period": "Декабрь", "webinars": 3, "homework": 4, "accuracy": 85}
        self.client.post(update("subjects"), form_data)
        self.assertFalse(CourseProgress.objects.exists())
        CourseSelection.objects.create(user=self.scholar, course=course)
        self.client.post(update("subjects"), {**form_data, "accuracy": 101})
        self.assertFalse(CourseProgress.objects.exists())
        self.client.post(update("subjects"), form_data)
        self.assertContains(self.client.get(f"{self.url}?tab=subjects"), "Декабрь")
        for section, text, kind in (("questions", "Вопрос о курсе", StaffNote.Kind.STUDENT_QUESTION),
                                    ("emotion", "Обсудили усталость", StaffNote.Kind.WELLBEING)):
            self.client.post(update(section), {"kind": kind, "responsible": self.staff.pk, "text": text})
            self.assertContains(self.client.get(f"{self.url}?tab={section}"), text)
            self.assertTrue(StaffNote.objects.filter(target_user=self.scholar, author=self.staff,
                                                     responsible=self.staff, kind=kind, text=text).exists())
