"""Документы по охране труда для подрядчика — те же генераторы, что в «Приёмах на работу»."""
import logging

from directory.models.document_template import DocumentTemplateType
from directory.views.documents.selection import get_auto_selected_document_types

logger = logging.getLogger(__name__)


# Типы, для которых есть генератор (как в «Приёмах на работу»)
GENERATED = {
    'all_orders', 'knowledge_protocol', 'doc_familiarization', 'personal_ot_card',
    'journal_example', 'siz_card', 'vvodny_journal_template',
}


def ot_choices():
    """Типы документов, которые показываются при приёме на работу и которые умеем собрать."""
    return [
        (t.code, t.name)
        for t in DocumentTemplateType.objects.filter(is_active=True, show_in_hiring=True)
        if t.code in GENERATED
    ]


def auto_selected(employee):
    return set(get_auto_selected_document_types(employee))


def generate(employee, document_types, user):
    """Возвращает (список (content, filename), список ошибок)."""
    from directory.document_generators.order_generator import generate_all_orders
    from directory.document_generators.protocol_generator import generate_knowledge_protocol
    from directory.document_generators.familiarization_generator import generate_familiarization_document
    from directory.document_generators.ot_card_generator import generate_personal_ot_card
    from directory.document_generators.journal_example_generator import generate_journal_example
    from directory.document_generators.siz_card_docx_generator import generate_siz_card_docx
    from directory.document_generators.vvodny_journal_generator import generate_vvodny_journal

    generators = {
        'all_orders': generate_all_orders,
        'knowledge_protocol': generate_knowledge_protocol,
        'doc_familiarization': generate_familiarization_document,
        'personal_ot_card': generate_personal_ot_card,
        'journal_example': generate_journal_example,
        'siz_card': generate_siz_card_docx,
        'vvodny_journal_template': generate_vvodny_journal,
    }
    names = dict(ot_choices())
    files, errors = [], []
    for code in document_types:
        generator = generators.get(code)
        if not generator:
            continue
        try:
            if code == 'doc_familiarization':
                result = generator(employee=employee, user=user, document_list=None)
            else:
                result = generator(employee=employee, user=user)
        except Exception:
            logger.exception('Договоры подряда: ошибка генерации %s для сотрудника %s', code, employee.pk)
            errors.append(names.get(code, code))
            continue
        for item in result if isinstance(result, list) else [result]:
            if isinstance(item, dict) and 'content' in item and 'filename' in item:
                content = item['content']
                files.append((content.getvalue() if hasattr(content, 'getvalue') else content, item['filename']))
        if not result:
            errors.append(names.get(code, code))
    return files, errors
