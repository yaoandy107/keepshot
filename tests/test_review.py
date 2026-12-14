import re

from keepshot.review import render_review_html

EVIL = "</script><img src=x onerror=alert(1)>.JPG"


def _payload():
    return {
        "run_id": "x-1",
        "source_dir": "/cards/<i>evil",
        "model": "gemini-decision-1",
        "estimated_cost_usd": 0.0,
        "photos": [
            {
                "name": EVIL,
                "thumb_rel": "thumbs/x.jpg",
                "captured_at": "2026-11-22T10:00:00",
                "cluster_id": 0,
                "keep_prob": 0.9,
                "decision": "keep",
                "note": EVIL,
            }
        ],
    }


def test_data_cannot_break_out_of_script_tag():
    html = render_review_html(_payload())
    script = html.split("<script>", 1)[1]
    assert script.count("</script>") == 1
    assert "<img src=x" not in html
    assert "\\u003c/script\\u003e" in html


def test_title_is_html_escaped():
    html = render_review_html(_payload())
    assert "&lt;i&gt;evil" in html
    assert not re.search(r"<i>evil", html)


def test_dynamic_text_is_escaped_in_card_and_filmstrip_markup():
    html = render_review_html(_payload())
    for expr in (
        "esc(p.name)",
        "esc(p.note)",
        'src="${esc(thumbUrl(p.thumb_rel))}"',
        'src="${esc(thumbUrl(frame.thumb_rel))}"',
        'alt="${esc(frame.name)}"',
    ):
        assert expr in html


def test_template_markers_in_folder_and_photo_names_stay_literal():
    payload = _payload()
    payload["source_dir"] = "/cards/__DATA_JSON__"
    payload["photos"][0]["name"] = "__TITLE__.JPG"
    html = render_review_html(payload)
    assert "<h1>__DATA_JSON__</h1>" in html
    assert '"name": "__TITLE__.JPG"' in html


def test_review_ui_is_binary_keep_reject():
    html = render_review_html(_payload())
    assert 'const DECISIONS = ["keep", "reject"];' in html
    assert 'data-filter="maybe"' not in html
