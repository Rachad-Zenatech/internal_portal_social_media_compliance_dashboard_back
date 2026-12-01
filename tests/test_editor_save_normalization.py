"""A small text edit must not turn unchanged paragraphs into formatting proposals."""
import unittest
from types import SimpleNamespace
from services.compliance.submissions.text_suggestion_groups import grouped_changes, equivalent_markup
from services.compliance.submissions import text_suggestion_diff as rich


class EditorSaveNormalizationTests(unittest.TestCase):
    def test_one_replacement_keeps_original_paragraphs_spaces_and_links(self):
        before = '<div>First <b>paragraph</b>.</div><div><br></div><div>Read <a href="https://example.com">this</a>.</div><div>#Drones #ZENA</div>'
        after = '<p>First <strong>paragraph</strong>.</p><p><br></p><p>Read <a href="https://example.com" target="_blank" rel="noopener noreferrer">this</a>.</p><p>test</p>'
        start = len('First paragraph.Read this.')
        group = SimpleNamespace(before_start=start,before_end=start+len('#Drones #ZENA'),after_start=start,after_end=start+4)
        changes = grouped_changes(before, after, [group])
        self.assertEqual(len(changes),1)
        self.assertFalse(changes[0]['formatting'])
        self.assertEqual(changes[0]['before_html'],'#Drones #ZENA')
        actual = rich.apply_change(before,dict(changes[0],id='replacement'),[])
        self.assertEqual(actual,before.replace('#Drones #ZENA','test'))

    def test_real_formatting_and_line_break_changes_are_not_ignored(self):
        for after in ['<p>Plain text</p>','<p><em>Plain</em> text</p>','<p><b>Plain</b><br> text</p>']:
            before='<p><b>Plain</b> text</p>'
            self.assertNotEqual(equivalent_markup(before),equivalent_markup(after))
            self.assertTrue(grouped_changes(before,after,[]))

    def test_spaces_lists_and_link_targets_remain_significant(self):
        for before,after in [('<p>a  b</p>','<p>a b</p>'),('<ul><li>x</li></ul>','<p>x</p>'),
          ('<p><a href="https://one.com">x</a></p>','<p><a href="https://two.com">x</a></p>')]:
            self.assertNotEqual(equivalent_markup(before),equivalent_markup(after))


if __name__ == '__main__':
    unittest.main()
