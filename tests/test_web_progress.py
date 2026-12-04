from web.progress import strip


def test_progress_wording_and_escaping():
    event = {"stage": "script_audit", "status": "needs_human", "percent": 100,
             "overall_percent": 23, "message_ru": "<Тест>", "message_uz": "Tekshiruv"}
    ru = strip([event], {"status": "review"}, "ru", [])
    assert "Ждёт решения" in ru
    assert "&lt;Тест&gt;" in ru
    uz = strip([event], {"status": "review"}, "uz", [])
    assert "Qaror kutilmoqda" in uz
    assert "23%" in uz
