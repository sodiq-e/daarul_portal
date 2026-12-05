import json
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.template.loader import render_to_string
from docx import Document
from PIL import Image

from exams.document_import import import_docx
from exams.export_utils import export_exam_to_docx, export_exam_to_pdf_html, fetch_image_bytes
from exams.models import Question
from exams.views import ExamPaperImportView


def make_docx():
    document = Document()
    document.add_heading('Section A: Multiple Choice', level=1)
    document.add_paragraph('1. Which colour is shown?')
    document.add_paragraph('A. Blue')
    document.add_paragraph('B. Green')
    buffer = BytesIO()
    document.save(buffer)
    buffer.seek(0)
    return buffer


class ExamDocumentImportTests(SimpleTestCase):
    def test_local_image_fetch_ignores_editable_diagram_fragment(self):
        with TemporaryDirectory() as temp_dir:
            diagram_path = Path(temp_dir) / 'diagram.png'
            diagram_path.write_bytes(b'diagram-image')

            with override_settings(BASE_DIR=temp_dir):
                self.assertEqual(
                    fetch_image_bytes('/diagram.png#daarul-diagram-v1=editable-source'),
                    b'diagram-image',
                )

    def test_pdf_template_renders_and_converts_without_sitewide_layout_css(self):
        exam = SimpleNamespace(
            school_class='Primary 1',
            subject='Mathematics',
            duration='1 Hour',
            term='First Term (2026/2027)',
            academic_session='2026/2027',
            scoring_enabled=False,
            instructions='Answer all questions.',
            sections=SimpleNamespace(all=lambda: []),
        )
        rendered = render_to_string('exams/exam_paper_pdf.html', {
            'exam_paper': exam,
            'sections_data': [],
            'school_name': 'Test School',
            'school_address': '12 School Road',
            'school_phone': '08012345678',
            'school_email': 'office@example.test',
            'school_logo': None,
            'motto': 'Knowledge for all',
            'font_size': '12pt',
            'font_size_override': '',
        })

        self.assertIn('Test School', rendered)
        self.assertNotIn('base.html', rendered)
        self.assertNotIn('.skip-link', rendered)
        self.assertNotIn('@keyframes', rendered)
        self.assertIn('.exam-paper-question-content figure.image img[alt="Editable diagram"]', rendered)

        try:
            from weasyprint import HTML
        except ImportError:
            self.skipTest('WeasyPrint is not installed')
        pdf = HTML(string=rendered).write_pdf()
        self.assertTrue(pdf.startswith(b'%PDF'))

    def test_docx_export_includes_school_branding_in_page_header(self):
        exam = SimpleNamespace(
            scoring_enabled=False,
            subject=SimpleNamespace(name='Mathematics'),
            school_class='Primary 1',
            term='First Term (2026/2027)',
            academic_session='2026/2027',
            duration='1 Hour',
            total_marks=100,
            instructions='',
            sections=SimpleNamespace(all=lambda: []),
            tenant=SimpleNamespace(name='Tenant School'),
        )
        school_settings = SimpleNamespace(
            school_name='Daarul Bayaan School',
            motto='Knowledge for all',
            school_address='12 School Road',
            school_phone='08012345678',
            school_email='office@example.test',
            logo=None,
        )

        output = export_exam_to_docx(exam, school_settings=school_settings)
        document = Document(BytesIO(output.getvalue()))
        header_text = '\n'.join(
            paragraph.text for paragraph in document.sections[0].header.paragraphs
        )

        self.assertIn('Daarul Bayaan School', header_text)
        self.assertIn('Knowledge for all', header_text)
        self.assertIn('12 School Road', header_text)
        self.assertIn('08012345678', header_text)
        self.assertIn('office@example.test', header_text)

    def test_question_supports_sub_questions_metadata(self):
        question = Question(
            question_text='Explain the process.',
            sub_questions=[
                {'label': 'a', 'text': 'State the first step.'},
                {'label': 'b', 'text': 'Describe the second step.'},
            ],
        )

        self.assertEqual(question.sub_questions[0]['label'], 'a')
        self.assertEqual(question.sub_questions[1]['text'], 'Describe the second step.')

    def test_builder_json_values_survive_html_attribute_rendering(self):
        rendered = render_to_string('exams/teacher_exam_form.html', {
            'exam_json': json.dumps({'sections': [], 'subject': 12}),
            'class_subject_map': json.dumps({'4': [{'id': 12, 'name': 'Values & Health'}]}),
            'save_draft_url': '/exams/exam-papers/save-draft/',
            'submit_url': '/exams/exam-papers/submit/',
            'import_document_url': '/exams/exam-papers/import-document/',
            'preview_url_template': '/exams/papers/0/preview/',
            'page_title': 'Edit Exam Paper',
        })

        class HiddenInputParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.values = {}

            def handle_starttag(self, tag, attrs):
                attributes = dict(attrs)
                if tag == 'input' and attributes.get('id') in {'exam-json', 'class-subject-map'}:
                    self.values[attributes['id']] = attributes.get('value')

        parser = HiddenInputParser()
        parser.feed(rendered)

        self.assertEqual(json.loads(parser.values['exam-json']), {'sections': [], 'subject': 12})
        self.assertEqual(
            json.loads(parser.values['class-subject-map']),
            {'4': [{'id': 12, 'name': 'Values & Health'}]},
        )

    def test_builder_config_is_rendered_inside_template_inheritance(self):
        rendered = render_to_string('exams/teacher_exam_form.html', {
            'exam_json': '{}',
            'class_subject_map': '{}',
            'save_draft_url': '/exams/exam-papers/save-draft/',
            'submit_url': '/exams/exam-papers/submit/',
            'import_document_url': '/exams/exam-papers/import-document/',
            'preview_url_template': '/exams/papers/0/preview/',
            'page_title': 'Create Exam Paper',
            'csrf_token': 'test-token',
        })

        self.assertIn('id="preview-url-template" value="/exams/papers/0/preview/"', rendered)
        self.assertIn('id="exam-json" value="{}"', rendered)
        self.assertIn('Drafts autosave every 10 seconds.', rendered)
        self.assertIn('setInterval(() => {', rendered)
        self.assertIn('}, 10000);', rendered)
        self.assertIn("window.addEventListener('online'", rendered)
        self.assertIn('localStorage.setItem(draftStorageKey', rendered)

    def test_diagrams_can_be_resized_and_inserted_inline_or_on_their_own_line(self):
        rendered = render_to_string('exams/teacher_exam_form.html', {
            'exam_json': '{}',
            'class_subject_map': '{}',
            'save_draft_url': '/exams/exam-papers/save-draft/',
            'submit_url': '/exams/exam-papers/submit/',
            'import_document_url': '/exams/exam-papers/import-document/',
            'preview_url_template': '/exams/papers/0/preview/',
            'page_title': 'Create Exam Paper',
        })

        self.assertIn('class="diagram-width" min="20" max="1200" value="180"', rendered)
        self.assertIn('Minimum diagram width (px)', rendered)
        self.assertIn('class="diagram-width-slider" min="20" max="600" step="5" value="180"', rendered)
        self.assertIn('<option value="inline" selected>In the paragraph</option>', rendered)
        self.assertIn('<option value="block">Own line</option>', rendered)
        self.assertIn('class="button edit-diagram-btn">Edit Selected Diagram</button>', rendered)
        self.assertIn("editTextBtn.textContent = 'Edit Text';", rendered)
        self.assertIn("this.selectedObject.text(updatedText);", rendered)
        self.assertIn("options.placement === 'inline' ? 'imageInline' : 'imageBlock'", rendered)
        self.assertIn('function addExamInlineFormatting(editor, textarea)', rendered)
        self.assertIn("attribute: 'examUnderline', label: 'U', tag: 'u'", rendered)
        self.assertIn("attribute: 'examStrikethrough', label: 'S', tag: 's'", rendered)
        self.assertIn("attribute: 'examSuperscript', label: 'x^2', tag: 'sup'", rendered)
        self.assertIn("attribute: 'examSubscript', label: 'x_2', tag: 'sub'", rendered)
        self.assertIn('writer.setSelectionAttribute(format.attribute, true);', rendered)
        self.assertIn("editor.execute('insertImage', { source: imageUrl, alt: 'Editable diagram' })", rendered)
        self.assertIn("DIAGRAM_SOURCE_FRAGMENT = 'daarul-diagram-v1='", rendered)
        self.assertIn('function decodeDiagramSource(imageUrl)', rendered)
        self.assertIn('loadFromSource(source) {', rendered)
        self.assertIn('node.listening(true);', rendered)
        self.assertIn('const clone = shape.clone();', rendered)
        self.assertIn('render-diagram-size">Render size</button>', rendered)
        self.assertIn('class="diagram-render-preview" hidden', rendered)
        self.assertIn('preview.dataset.diagramUrl = url;', rendered)
        self.assertIn('preview.textContent = `Diagram in the editor:', rendered)
        self.assertNotIn('<img alt="Diagram size preview"', rendered)
        self.assertIn("editor.model.document.getRoot()", rendered)
        self.assertIn('function resizeImageDataURL(source, width)', rendered)
        self.assertIn('function renderDiagramSourceAtWidth(source, targetWidth)', rendered)
        self.assertIn('canvas.height = Math.max(1, Math.round(image.naturalHeight * canvas.width / image.naturalWidth));', rendered)
        self.assertIn("writer.setAttribute('src', resizedUrl, image)", rendered)
        self.assertNotIn('resizedWidth', rendered)
        self.assertIn('const result = await uploadDataURL(diagram.dataURL);', rendered)
        self.assertIn('const source = decodeDiagramSource(url);', rendered)
        self.assertIn('const pixelRatio = targetWidth ? Math.max(1, targetWidth / (right - left)) : 2;', rendered)
        self.assertIn('if (insertImageUrl(editor, options.textarea, result.url, options, insertionSelection, diagram.source)) {', rendered)
        self.assertIn('const saved = await saveDraft();', rendered)
        self.assertIn('window.addEventListener(\'mouseup\', this.handleWindowMouseUp)', rendered)
        self.assertIn('const shapes = Array.from(this.layer.getChildren()).filter(shape => !shape._isPreview);', rendered)
        self.assertIn('const exportStage = new Konva.Stage({', rendered)
        self.assertIn('shapes.forEach(shape => drawingGroup.add(shape.clone({ listening: false })));', rendered)
        self.assertIn('return { dataURL: exportStage.toDataURL({ pixelRatio }), source };', rendered)
        self.assertNotIn('return this.layer.toDataURL({', rendered)
        self.assertNotIn('return this.stage.toDataURL({ pixelRatio: 2 });', rendered)
        self.assertIn('this.finishDrawing();', rendered)
        self.assertIn('touch-action: none;', rendered)
        self.assertIn('document.body.style.overflow = \'hidden\';', rendered)
        self.assertIn('name="viewport" content="width=device-width, initial-scale=0.6"', rendered)
        self.assertIn('document.documentElement.appendChild(modal);', rendered)
        self.assertIn('className = \'diagram-builder-header\';', rendered)
        self.assertIn('modal.appendChild(header);', rendered)
        self.assertIn('modal.appendChild(toolbar);', rendered)
        self.assertIn('modal.appendChild(canvasContainer);', rendered)
        self.assertIn('height: clamp(128px, 24dvh, 180px);', rendered)
        self.assertIn('z-index: 5;', rendered)
        self.assertIn('position: absolute;', rendered)
        self.assertIn('z-index: 6;', rendered)
        self.assertIn('height: calc(72px + env(safe-area-inset-bottom, 0px));', rendered)
        self.assertIn('modal.appendChild(footer);', rendered)
        self.assertIn('overflow-y: auto;', rendered)
        self.assertIn('width: auto !important;', rendered)
        self.assertIn('isolation: isolate;', rendered)
        self.assertIn('touch-action: auto;', rendered)
        self.assertIn('touch-action: pan-x;', rendered)
        self.assertIn('touch-action: none;', rendered)
        self.assertIn('const width = viewport ? viewport.width : window.innerWidth;', rendered)
        self.assertIn('viewport.addEventListener(\'scroll\', updateModalViewport);', rendered)
        self.assertIn('document.documentElement.style.overflow = \'hidden\';', rendered)
        self.assertIn('className = \'diagram-builder-tools\';', rendered)
        self.assertIn('min-height: 40px;', rendered)
        self.assertIn('className = \'diagram-zoom-controls\';', rendered)
        self.assertIn('builder.zoomAt(1 / 1.25)', rendered)
        self.assertIn('builder.zoomAt(1.25)', rendered)
        self.assertIn('builder.resetZoom()', rendered)
        self.assertIn('this.updatePinch(e.evt);', rendered)
        self.assertIn('this.stage.position(position);', rendered)
        self.assertIn('this.pinchStartMidpoint = this.getTouchMidpoint(e.evt.touches);', rendered)
        self.assertIn('getDrawingPointerPosition()', rendered)
        self.assertIn('this.resizeObserver = new ResizeObserver(() => this.resizeToContainer());', rendered)
        self.assertIn('this.resizeObserver.disconnect();', rendered)
        self.assertIn('this.stage.size({ width, height });', rendered)
        self.assertIn('this.gridLayer.listening(false);', rendered)

        preview_template = render_to_string('exams/exam_paper_preview.html', {
            'exam': SimpleNamespace(
                pk=1, school_class='Class 1', subject='Mathematics', duration='1 hour',
                term='First Term', academic_session='2026/2027', scoring_enabled=False,
                total_marks=100, instructions='',
            ),
            'sections_data': [],
        })
        self.assertIn('.exam-paper-question-content figure.image', preview_template)
        self.assertIn('.exam-paper-question-content figure.image img', preview_template)
        self.assertIn('.exam-paper-question-content img[alt="Editable diagram"]', preview_template)
        self.assertIn('.exam-paper-question-content figure.image img[alt="Editable diagram"]', preview_template)
        self.assertIn('max-width: 100% !important;', preview_template)
        self.assertIn('max-height: none !important;', preview_template)
        self.assertIn('max-width: 120px !important;', preview_template)
        self.assertIn('max-height: 90px !important;', preview_template)

        print_template = render_to_string('exams/print_exam_paper.html', {
            'exam_paper': SimpleNamespace(
                pk=1, school_class='Class 1', subject='Mathematics', duration='1 hour',
                term='First Term', academic_session='2026/2027', scoring_enabled=False,
                total_marks=100, instructions='',
            ),
            'sections_data': [],
        })
        self.assertIn('.exam-paper-question-content figure.image', print_template)
        self.assertIn('.exam-paper-question-content img[alt="Editable diagram"]', print_template)
        self.assertIn('.exam-paper-question-content figure.image img[alt="Editable diagram"]', print_template)
        self.assertIn('max-width: 100% !important;', print_template)
        self.assertIn('max-height: none !important;', print_template)
        self.assertIn('max-width: 120px !important;', print_template)
        self.assertIn('max-height: 90px !important;', print_template)

    def test_preview_context_includes_sub_questions_and_font_overrides(self):
        from exams.exam_workflow_views import ExamPaperPreviewView

        question = SimpleNamespace(
            question_text='Explain the process.',
            marks=5,
            resource_notes='',
            sub_questions=[{'label': 'a', 'text': 'State the first step.'}],
            options=SimpleNamespace(all=lambda: []),
        )
        section = SimpleNamespace(
            questions=SimpleNamespace(all=lambda: [question]),
        )
        exam = SimpleNamespace(
            teacher=SimpleNamespace(username='teacher'),
            approval_status='draft',
            sections=SimpleNamespace(prefetch_related=lambda *args, **kwargs: [section]),
        )

        view = ExamPaperPreviewView()
        view.request = SimpleNamespace(
            user=SimpleNamespace(username='teacher'),
            GET={'font_family': 'Cambria', 'font_size': '20pt'},
        )
        view.get_object = lambda: exam
        view.object = exam

        context = view.get_context_data()

        self.assertEqual(
            context['sections_data'][0]['questions'][0]['sub_questions'],
            [{'label': 'a', 'text': 'State the first step.'}],
        )
        self.assertEqual(context['font_family_override'], 'Cambria')
        self.assertEqual(context['font_size_override'], '20pt')

    def test_scoring_controls_are_opt_in_and_student_preview_hides_disabled_marks(self):
        rendered_form = render_to_string('exams/teacher_exam_form.html', {
            'exam_json': '{}',
            'class_subject_map': '{}',
            'save_draft_url': '/exams/exam-papers/save-draft/',
            'submit_url': '/exams/exam-papers/submit/',
            'import_document_url': '/exams/exam-papers/import-document/',
            'preview_url_template': '/exams/papers/0/preview/',
            'page_title': 'Create Exam Paper',
        })
        self.assertIn('id="id_scoring_enabled" type="checkbox"', rendered_form)
        self.assertIn('class="col-lg-4 scoring-field"', rendered_form)
        self.assertIn('scoring_enabled: scoringEnabled', rendered_form)

        exam = SimpleNamespace(
            pk=1,
            school_class='Class 1',
            subject='Mathematics',
            duration='1 hour',
            term='First Term',
            academic_session='2026/2027',
            scoring_enabled=False,
            total_marks=100,
            instructions='',
        )
        rendered_preview = render_to_string('exams/exam_paper_preview.html', {
            'exam': exam,
            'sections_data': [],
        })
        self.assertNotIn('<strong>Total Marks:</strong>', rendered_preview)

        exam.scoring_enabled = True
        rendered_preview = render_to_string('exams/exam_paper_preview.html', {
            'exam': exam,
            'sections_data': [],
        })
        self.assertIn('<strong>Total Marks:</strong> 100', rendered_preview)

    def test_pdf_export_suppresses_marks_when_scoring_is_disabled(self):
        question = SimpleNamespace(
            question_text='Question',
            marks=5,
            teacher_guide='',
            options=SimpleNamespace(all=lambda: []),
        )
        section = SimpleNamespace(
            get_section_type_display=lambda: 'Theory',
            title='Section A',
            instruction='',
            marks_allocation=5,
            questions=SimpleNamespace(all=lambda: [question]),
        )
        exam = SimpleNamespace(
            scoring_enabled=False,
            sections=SimpleNamespace(all=lambda: [section]),
        )

        context = export_exam_to_pdf_html(exam, include_marks=True)

        self.assertFalse(context['include_marks'])
        self.assertIsNone(context['sections'][0]['marks_allocation'])
        self.assertIsNone(context['sections'][0]['questions'][0]['marks'])

    def test_import_endpoint_returns_sections_for_approved_teacher(self):
        request = RequestFactory().post(
            '/exams/exam-papers/import-document/',
            {
                'document': SimpleUploadedFile(
                    'paper.docx',
                    make_docx().getvalue(),
                    content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                ),
                'mode': 'editable_questions',
            },
        )
        request.user = SimpleNamespace(is_authenticated=True, teacher_profile=object())

        with patch('exams.views.user_profile_approved', return_value=True):
            response = ExamPaperImportView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)['sections'][0]['section_type'], 'objective')

    def test_editable_import_parses_questions_and_options(self):
        sections = import_docx(make_docx(), 'editable_questions')

        self.assertEqual(len(sections), 1)
        self.assertEqual(sections[0]['title'], 'Multiple Choice')
        self.assertEqual(sections[0]['section_type'], 'objective')
        self.assertEqual(sections[0]['questions'][0]['question_text'], '<p>Which colour is shown?</p>')
        self.assertEqual(
            sections[0]['questions'][0]['options'],
            [
                {'option_label': 'A', 'option_text': 'Blue'},
                {'option_label': 'B', 'option_text': 'Green'},
            ],
        )

    def test_preserve_import_keeps_document_content_and_embedded_images(self):
        document = Document()
        document.add_paragraph('Identify this picture:')
        image_buffer = BytesIO()
        Image.new('RGB', (12, 12), color='blue').save(image_buffer, format='PNG')
        image_buffer.seek(0)
        document.add_picture(image_buffer)
        docx_buffer = BytesIO()
        document.save(docx_buffer)
        docx_buffer.seek(0)

        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                sections = import_docx(docx_buffer, 'preserve_document')

        question_html = sections[0]['questions'][0]['question_text']
        self.assertIn('Identify this picture:', question_html)
        self.assertIn('<img src="/media/exam_resources/', question_html)

    def test_rejects_invalid_document_and_mode(self):
        with self.assertRaisesMessage(ValueError, 'valid .docx'):
            import_docx(BytesIO(b'not a Word file'), 'preserve_document')
        with self.assertRaisesMessage(ValueError, 'valid Word import mode'):
            import_docx(make_docx(), 'unknown')
