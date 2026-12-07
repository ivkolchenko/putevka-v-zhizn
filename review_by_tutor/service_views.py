from io import BytesIO
from collections import defaultdict
from decimal import Decimal

from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.exceptions import PermissionDenied
from django.db.models import Prefetch
from django.http import HttpResponse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment
from openpyxl.utils import get_column_letter

from family_income.models import (
    FamilyIncomeCase, FamilyIncomeDecision, FamilyIncomeDocument,
)
from my_study.models import Course, CourseSelection, School
from review_by_tutor.services.staff_users import build_staff_users_queryset
from review_by_tutor.views import _staff_check
from scholar_form.models import UserPersonalData


def _dt(value):
    if not value:
        return ""
    try:
        return timezone.localtime(value).strftime("%d.%m.%Y %H:%M")
    except Exception:
        return str(value)


def _d(value):
    if not value:
        return ""
    try:
        return value.strftime("%d.%m.%Y")
    except Exception:
        return str(value)


def _bool(value):
    if value is None:
        return ""
    return "Да" if value else "Нет"


FAMILY_INCOME_EXPORT_HEADERS = (
    "ID пользователя",
    "Email",
    "Статус карточки",
    "Год дохода",
    "Количество членов семьи",
    "Характеристика семьи",
    "Автоматический среднемесячный доход семьи",
    "Автоматический среднемесячный доход на члена семьи",
    "Ручной среднемесячный доход на члена семьи",
    "Комментарий к ручной корректировке",
)


def _append_family_income_sheet(workbook, users):
    """Добавляет служебный лист, не меняя схему основного листа экспорта."""
    ws = workbook.create_sheet("Семья и доход")
    ws.append(FAMILY_INCOME_EXPORT_HEADERS)

    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(vertical="top", wrap_text=True)
    ws.row_dimensions[1].height = 42

    user_ids = [user.pk for user in users]
    cases = (
        FamilyIncomeCase.objects
        .filter(user_info__user_id__in=user_ids)
        .select_related("user_info")
        .prefetch_related(
            Prefetch(
                "family_income_documents",
                queryset=(
                    FamilyIncomeDocument.objects
                    .filter(category=FamilyIncomeDocument.Category.INCOME)
                    .select_related("income_evidence__year")
                ),
                to_attr="income_documents_for_export",
            ),
            Prefetch(
                "decisions",
                queryset=FamilyIncomeDecision.objects.select_related("year"),
                to_attr="decisions_for_export",
            ),
        )
    )
    cases_by_user_id = {case.user_info.user_id: case for case in cases}

    for user in users:
        case = cases_by_user_id.get(user.pk)
        if not case:
            ws.append([user.pk, user.email, "", "", "", "", "", "", "", ""])
            continue

        automatic_total_by_year = defaultdict(Decimal)
        years_with_automatic_amount = set()
        years = set()
        for item in case.income_documents_for_export:
            evidence = getattr(item, "income_evidence", None)
            if not evidence:
                continue
            year = evidence.year.year
            years.add(year)
            if evidence.average_monthly_amount is not None:
                automatic_total_by_year[year] += evidence.average_monthly_amount
                years_with_automatic_amount.add(year)

        decisions_by_year = {
            decision.year.year if decision.year else None: decision
            for decision in case.decisions_for_export
        }
        years.update(decisions_by_year)

        if not years:
            years = {None}

        for year in sorted(years, key=lambda value: value is None):
            has_automatic_amount = year in years_with_automatic_amount
            automatic_total = automatic_total_by_year[year] if has_automatic_amount else None
            automatic_per_member = (
                automatic_total / case.family_members_count
                if automatic_total is not None and case.family_members_count
                else None
            )
            decision = decisions_by_year.get(year)
            ws.append([
                user.pk,
                user.email,
                case.get_status_display(),
                year or "",
                case.family_members_count,
                case.family_characteristics,
                automatic_total,
                automatic_per_member,
                decision.amount_per_member if decision else None,
                decision.comment if decision else "",
            ])

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for row in ws.iter_rows():
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    for column in ("G", "H", "I"):
        ws.column_dimensions[column].width = 22
        for cell in ws[column][1:]:
            cell.number_format = '#,##0.00 "₽"'

    widths = {
        "A": 14,
        "B": 30,
        "C": 18,
        "D": 14,
        "E": 20,
        "F": 42,
        "J": 42,
    }
    for column, width in widths.items():
        ws.column_dimensions[column].width = width


def _format_export_sheet(ws, widths):
    """Применяет единое оформление к служебным листам выгрузки."""
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(vertical="top", wrap_text=True)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    for column, width in widths.items():
        ws.column_dimensions[column].width = width


def _append_study_sheets(workbook, users):
    """Добавляет справочники онлайн-школ и курсов и выбор курсов детьми."""
    user_ids = [user.pk for user in users]
    selected_count_by_course = defaultdict(int)

    selections = list(
        CourseSelection.objects
        .filter(user_id__in=user_ids)
        .select_related("user__user_info", "course__school", "course__subject")
        .order_by(
            "user__user_info__last_name",
            "user__user_info__first_name",
            "user__email",
            "course__school__name",
            "course__title",
        )
    )
    selections_by_user_id = defaultdict(list)
    for selection in selections:
        selections_by_user_id[selection.user_id].append(selection)
        selected_count_by_course[selection.course_id] += 1

    schools_ws = workbook.create_sheet("Онлайн-школы")
    schools_ws.append((
        "ID школы", "Онлайн-школа", "Описание", "Сайт", "Количество курсов",
    ))
    schools = School.objects.prefetch_related("courses").order_by("name")
    for school in schools:
        schools_ws.append([
            school.pk,
            school.name,
            school.description,
            school.website,
            len(school.courses.all()),
        ])
    _format_export_sheet(
        schools_ws,
        {"A": 12, "B": 32, "C": 56, "D": 40, "E": 20},
    )

    courses_ws = workbook.create_sheet("Курсы")
    courses_ws.append((
        "ID курса",
        "ID школы",
        "Онлайн-школа",
        "Курс",
        "Предмет",
        "Описание",
        "Ссылка",
        "Доступен альтернативному треку",
        "Выбрали детей в выгрузке",
    ))
    courses = Course.objects.select_related("school", "subject").order_by("school__name", "title")
    for course in courses:
        courses_ws.append([
            course.pk,
            course.school_id,
            course.school.name,
            course.title,
            course.subject.name,
            course.description,
            course.link,
            _bool(course.available_to_alternative),
            selected_count_by_course[course.pk],
        ])
    _format_export_sheet(
        courses_ws,
        {
            "A": 12, "B": 12, "C": 30, "D": 34, "E": 24,
            "F": 56, "G": 40, "H": 28, "I": 24,
        },
    )

    children_ws = workbook.create_sheet("Дети и курсы")
    children_ws.append((
        "ID пользователя",
        "Email",
        "Фамилия",
        "Имя",
        "Отчество",
        "Регион",
        "Город",
        "Класс в следующем году",
        "ID школы",
        "Онлайн-школа",
        "ID курса",
        "Курс",
        "Предмет",
        "Мотивация",
        "Нужен куратор",
        "Дата выбора",
    ))
    for user in users:
        ui = getattr(user, "user_info", None)
        user_selections = selections_by_user_id.get(user.pk) or [None]
        for selection in user_selections:
            course = selection.course if selection else None
            children_ws.append([
                user.pk,
                user.email,
                ui.last_name if ui else user.last_name,
                ui.first_name if ui else user.first_name,
                ui.middle_name if ui else "",
                ui.region if ui else "",
                ui.city if ui else "",
                ui.next_year_class_digit if ui else "",
                course.school_id if course else "",
                course.school.name if course else "",
                course.pk if course else "",
                course.title if course else "",
                course.subject.name if course else "",
                selection.motivation if selection else "",
                _bool(selection.need_tutor) if selection else "",
                _dt(selection.created_at) if selection else "",
            ])
    _format_export_sheet(
        children_ws,
        {
            "A": 16, "B": 30, "C": 20, "D": 18, "E": 20,
            "F": 22, "G": 22, "H": 24, "I": 12, "J": 30,
            "K": 12, "L": 34, "M": 24, "N": 56, "O": 18, "P": 20,
        },
    )


def _append_personal_data_sheet(workbook, users):
    fields = (
        "last_name", "first_name", "middle_name",
        "passport_series", "passport_number", "passport_issued_at",
        "passport_issued_by", "passport_department_code", "registration_address",
        "bank_name", "bank_account", "bank_bik", "bank_correspondent_account",
        "snils", "phone", "email",
    )
    sheet = workbook.create_sheet("Персональные данные")
    headers = [str(UserPersonalData._meta.get_field(field).verbose_name) for field in fields]
    sheet.append(["ID участника", *headers])
    for user in users:
        data = user.accepted_personal_data
        if data is None:
            continue
        values = [
            _d(data.passport_issued_at) if field == "passport_issued_at" else getattr(data, field)
            for field in fields
        ]
        sheet.append([user.pk, *values])
        for cell in sheet[sheet.max_row][1:]:
            cell.data_type = "s"
    _format_export_sheet(sheet, {
        get_column_letter(index): 16 if index == 1 else 24
        for index in range(1, len(fields) + 2)
    })


@login_required
@user_passes_test(_staff_check)
def export_users_xlsx(request):
    include_personal_data = request.GET.get("include_personal_data") == "1"
    if include_personal_data and not request.user.has_perm("scholar_form.export_userpersonaldata"):
        raise PermissionDenied
    qs = build_staff_users_queryset(request)
    if include_personal_data:
        qs = qs.prefetch_related(Prefetch(
            "personal_data",
            queryset=UserPersonalData.objects.filter(accepted_at__isnull=False),
            to_attr="accepted_personal_data",
        ))
    users = list(qs)

    wb = Workbook()
    ws = wb.active
    ws.title = "Пользователи"

    MAX_TESTS = 1

    test_headers = []
    for i in range(1, MAX_TESTS + 1):
        test_headers += [
            f"test{i}_title",
            f"test{i}_status",
            f"test{i}_numeric_grade",
            f"test{i}_verbal_grade",
            f"test{i}_logical_grade",
            f"test{i}_numeric_percentile",
            f"test{i}_verbal_percentile",
            f"test{i}_logical_percentile",
            f"test{i}_due_at",
            f"test{i}_completed_at",
        ]

    headers = [
                  # User
                  "Email",

                  "UI Фамилия",
                  "UI Имя",
                  "UI Отчество",
                  "UI Пол",
                  "UI Дата рождения",
                  "UI номер телефона",
                  "UI регион",
                  "UI город",
                  "UI адрес",

                  "Это персонал?",
                  "Дата регистрации",
                  "Дата последнего входа в систему",

                  # TelegramAccount
                  "TG username",
                  "TG имя",
                  "TG фамилия",
                  "TG language_code",
                  "TG подтверждён?",

                  # MotivationLetter
                  "ML обработано нейронкой?",
                  "ML дедлайн",
                  "ML баллы от персонала",
                  "ML рейтинг от персонала",
                  "ML комментарий на дописывание",
                  "ML дописывание запрошено в",
                  "ML дописывание запрошено от (id персонала)",
                  "ML статус",
                  "ML отправлено",
                  "ML word_count",

                  # UserInfo
                  "UI шаг отбора",
                  "UI статус анкеты",
                  "UI комментарий доработки",
                  "UI доработка запрошена в",
                  "UI аватар (ссылка)",
                  "UI status",



                  "UI название школы",
                  "UI адрес школы",
                  "UI классный руководитель",
                  "UI класс в следующем году обучения",
                  "UI профиль класса",
                  "UI планируемые экзамены",
                  "UI оценки по предметам",

                  "UI олимпиадные планы",
                  "UI планы на поступление",
                  "UI приоритетные вузы",
                  "UI направления",

                  "UI мама",
                  "UI папа",
                  "UI опекун",
                  "UI количество сиблингов",
                  "UI сиблинги",
                  "UI размер семьи",
                  "UI доход на одного члена",
                  "UI статус малоимущих",
                  "UI субсидии от государства",
                  "UI другие факторы",
                  "UI есть компьютер с интернетом",

                  "UI ссылка на вк",
                  "UI достижения",
                  "UI план подготовки",
                  "UI помощь о фонда",
                  "UI откуда услышал про программу",
                  "UI готов участвовать",

                  "UI согласен с условиями программы",
                  "UI согласен с политикой конфиденциальности",
                  "UI согласен на обработку персональных данных",
                  "UI согласен предоставить документы",

                  "UI итог от персонала",
                  "UI средние оценки за последние несколько периодов",
                  "UI семейный материальный статус",
                  "UI внутренний учебный профиль",

                  "UI многодетная семья",
                  "UI неполная семья",
                  "UI инвалидность кандидата",
                  "UI сирота или под опекой",
                  "UI потеря кормильца",
                  "UI инвалидность близкого",
                  "UI родитель-пенсионер",
                  "UI родитель на сво",
                  "UI сиблинг выпускника",

                  "UI тип населённого пункта",
                  "UI другие факты о жизненной ситуации",

                  # ScholarVideo
                  "VIDEO обзор",
                  "VIDEO баллы",
                  "VIDEO дедлайн",
                  "VIDEO ссылка на файл",
              ] + test_headers

    ws.append(headers)

    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(vertical="top", wrap_text=True)

    for user in users:
        ui = getattr(user, "user_info", None)
        tg = getattr(user, "telegram_account", None)
        ml = getattr(user, "motivation_letter", None)
        video = getattr(user, "scholar_video", None)

        planned_exams = ""
        if ui:
            planned_exams = ", ".join(
                str(x) for x in ui.planned_exams.all()
            )

        tests = list(user.test_assignments.all())
        tests = list(user.test_assignments.all().order_by("assigned_at")[:MAX_TESTS])

        test_cells = []

        for t in tests:
            test_cells += [
                t.title,
                t.status,
                t.numeric_grade,
                t.verbal_grade,
                t.logical_grade,
                t.numeric_percentile,
                t.verbal_percentile,
                t.logical_percentile,
                _dt(t.due_at),
                _dt(t.completed_at),
            ]

        missing = MAX_TESTS - len(tests)

        for _ in range(missing):
            test_cells += [""] * 10

        row = [
                  # User
                  user.email,

                  ui.last_name if ui else "",
                  ui.first_name if ui else "",
                  ui.middle_name if ui else "",
                  ui.gender if ui else "",
                  _d(ui.birth_date) if ui else "",
                  ui.phone if ui else "",
                  ui.region if ui else "",
                  ui.city if ui else "",
                  ui.address if ui else "",

                  _bool(user.is_staff),
                  _dt(user.date_joined),
                  _dt(user.last_login),

                  # TelegramAccount
                  tg.username if tg else "",
                  tg.first_name if tg else "",
                  tg.last_name if tg else "",
                  tg.language_code if tg else "",
                  _bool(tg.telegram_verified) if tg else "",

                  # MotivationLetter
                  _bool(ml.is_done) if ml else "",
                  _dt(ml.deadline_at) if ml else "",
                  ml.admin_score if ml else "",
                  ml.admin_rating if ml else "",
                  ml.revision_comment if ml else "",
                  _dt(ml.revision_requested_at) if ml else "",
                  ml.revision_requested_by_id if ml else "",
                  ml.status if ml else "",
                  _dt(ml.submitted_at) if ml else "",
                  ml.word_count() if ml else "",

                  # UserInfo
                  ui.selection_step if ui else "",
                  ui.form_status if ui else "",
                  ui.revision_comment if ui else "",
                  _dt(ui.revision_requested_at) if ui else "",
                  ui.avatar.url if ui and ui.avatar else "",
                  ui.status if ui else "",



                  ui.school_name if ui else "",
                  ui.school_address if ui else "",
                  ui.class_teacher if ui else "",
                  ui.next_year_class_digit if ui else "",
                  ui.class_profile if ui else "",
                  planned_exams,
                  ui.subject_grades if ui else "",

                  ui.olympiad_plans if ui else "",
                  ui.admission_path if ui else "",
                  ui.target_universities if ui else "",
                  ui.specializations if ui else "",

                  ui.mother if ui else "",
                  ui.father if ui else "",
                  ui.legal_guardian if ui else "",
                  ui.siblings_count if ui else "",
                  ui.siblings_info if ui else "",
                  ui.family_size if ui else "",
                  ui.income_per_member if ui else "",
                  ui.is_low_income if ui else "",
                  ui.receives_subsidy if ui else "",
                  ui.other_factors if ui else "",
                  ui.has_pc_with_internet if ui else "",

                  ui.vk if ui else "",
                  ui.achievements if ui else "",
                  ui.preparation_plan if ui else "",
                  ui.foundation_help if ui else "",
                  ui.heard_about_program if ui else "",
                  ui.willing_to_participate if ui else "",

                  _bool(ui.agree_program_conditions) if ui else "",
                  _bool(ui.agree_privacy_policy) if ui else "",
                  _bool(ui.agree_processing) if ui else "",
                  _bool(ui.agree_documents) if ui else "",

                  ui.tutor_summary if ui else "",
                  ui.avg_grade_last_period if ui else "",
                  ui.family_material_status if ui else "",
                  ui.internal_study_profile if ui else "",

                  _bool(ui.is_large_family) if ui else "",
                  _bool(ui.is_single_parent_family) if ui else "",
                  _bool(ui.has_candidate_disability) if ui else "",
                  _bool(ui.is_orphan_or_under_guardianship) if ui else "",
                  _bool(ui.has_breadwinner_loss) if ui else "",
                  _bool(ui.has_relative_disability) if ui else "",
                  _bool(ui.is_parent_pensioner) if ui else "",
                  _bool(ui.is_parent_in_svo) if ui else "",
                  _bool(ui.has_alumni_sibling) if ui else "",

                  ui.settlement_type if ui else "",
                  ui.life_situation_notes if ui else "",

                  # ScholarVideo
                  video.review if video else "",
                  video.score if video else "",
                  _dt(video.deadline_at) if video else "",
                  video.yandex_disk_path if video and video.yandex_disk_path else (video.file.url if video and video.file else ""),
              ] + test_cells

        if len(headers) != len(row):
            raise ValueError(f"Header/row mismatch: {len(headers)} != {len(row)}")
        ws.append(row)

    _append_family_income_sheet(wb, users)
    _append_study_sheets(wb, users)
    if include_personal_data:
        _append_personal_data_sheet(wb, users)

    # Немного приводим лист в порядок
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    for row in ws.iter_rows():
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    widths = {
        "A": 12,
        "B": 20,
        "C": 18,
        "D": 18,
        "E": 28,
    }

    for col, width in widths.items():
        ws.column_dimensions[col].width = width

    for col_idx in range(6, len(headers) + 1):
        ws.column_dimensions[get_column_letter(col_idx)].width = 22

    output = BytesIO()
    wb.save(output)
    output.seek(0)

    filename = f"users_export_{timezone.now().strftime('%Y%m%d_%H%M%S')}.xlsx"

    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    if include_personal_data:
        add_never_cache_headers(response)
    return response
