import json

import pytest

from test_activities import OPEN, activity
from test_app import School, execute, lecture


def test_non_ascii_ocr_is_retried_without_submitting(tmp_path):
    school = School()
    school.activities = [lecture()]
    assert execute(school, tmp_path, recognize=lambda _: '中文验证码') == 130
    assert school.submitted == []
    saved = json.loads((tmp_path / 'task.json').read_text())
    assert 'cooldowns' not in saved and not saved.get('retry_at')


def test_conflicting_duplicate_candidates_skip_only_that_activity(tmp_path):
    school = School()
    school.activities = [lecture(), lecture(HDMC='different title')]
    assert execute(school, tmp_path) == 130
    assert not school.submitted
    assert 'activity_schema_unknown' not in (tmp_path / 'events.log').read_text()


def test_identical_duplicate_candidates_submit_once(tmp_path):
    school = School()
    school.activities = [lecture(), lecture()]
    assert execute(school, tmp_path) == 130
    assert school.submitted == ['one']


@pytest.mark.parametrize('changes', [
    {'JZXL_DISPLAY': '不允许的类别', 'FBZT': '-1'},
    {'JZMC': '【线上】系统测试'},
])
def test_filtered_duplicate_cannot_hide_contradictory_record(tmp_path, changes):
    school = School()
    school.activities = [activity(), activity(**changes)]
    assert execute(school, tmp_path, clock=lambda: OPEN) == 130
    assert not school.submitted
    assert 'activity_schema_unknown' not in (tmp_path / 'events.log').read_text()
