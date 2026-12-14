"""Login and invite codes: the role comes from the account, not from a sidebar switch."""

import re
import sqlite3
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from onboarding_map.mapper import validate
from onboarding_map.store import Store

APP = str(Path(__file__).resolve().parents[1] / "src" / "onboarding_map" / "app.py")
PASSWORD = "correct-horse"


def fresh_app() -> AppTest:
    return AppTest.from_file(APP, default_timeout=60).run()


def page_text(at: AppTest) -> str:
    return " ".join(m.value for m in at.markdown)


def login(at: AppTest, username: str, password: str = PASSWORD) -> AppTest:
    at.text_input(key="login-username").input(username)
    at.text_input(key="login-password").input(password)
    return at.button(key="login-btn").click().run()


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    db = tmp_path / "app.db"
    monkeypatch.setenv("ONBOARDING_DB_PATH", str(db))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr("onboarding_map.config.load_dotenv", lambda *a, **k: None)
    return db


@pytest.fixture
def accounts(app_env, snap, good_draft):
    store = Store(app_env)
    store.create_user("bob", PASSWORD, "member")
    code = store.create_invite("bob", "newcomer")
    store.register_with_invite(code, "alice", PASSWORD)
    map_id = store.save_map(snap, good_draft, validate(good_draft, snap))
    store.review_claim(map_id, "m:a:purpose", "flag")
    return store, map_id


# --- Store -------------------------------------------------------------------------------------


def test_authenticate_checks_password(tmp_path):
    store = Store(tmp_path / "s.db")
    store.create_user("bob", PASSWORD, "member")
    user = store.authenticate("bob", PASSWORD)
    assert (user.username, user.role) == ("bob", "member")
    assert store.authenticate("bob", "wrong-password") is None
    assert store.authenticate("nobody", PASSWORD) is None


def test_password_is_not_stored_in_plain_text(tmp_path):
    db = tmp_path / "s.db"
    Store(db).create_user("bob", PASSWORD, "member")
    assert PASSWORD.encode() not in db.read_bytes()


def test_username_unique_ignoring_case(tmp_path):
    store = Store(tmp_path / "s.db")
    store.create_user("Bob", PASSWORD, "member")
    with pytest.raises(ValueError):
        store.create_user("bob", PASSWORD, "member")
    assert store.authenticate("BOB", PASSWORD).username == "Bob"


@pytest.mark.parametrize("username, password", [("", PASSWORD), ("   ", PASSWORD), ("bob", "short")])
def test_rejects_blank_username_or_short_password(tmp_path, username, password):
    with pytest.raises(ValueError):
        Store(tmp_path / "s.db").create_user(username, password, "member")


def test_has_users(tmp_path):
    store = Store(tmp_path / "s.db")
    assert not store.has_users()
    store.create_user("bob", PASSWORD, "member")
    assert store.has_users()


def test_invite_creates_account_with_invite_role_once(tmp_path):
    store = Store(tmp_path / "s.db")
    store.create_user("bob", PASSWORD, "member")
    code = store.create_invite("bob", "newcomer")
    alice = store.register_with_invite(f"  {code.lower()} ", "alice", PASSWORD)
    assert (alice.username, alice.role) == ("alice", "newcomer")
    with pytest.raises(ValueError):
        store.register_with_invite(code, "mallory", PASSWORD)
    assert store.authenticate("mallory", PASSWORD) is None


def test_invite_can_add_another_existing_member(tmp_path):
    store = Store(tmp_path / "s.db")
    store.create_user("bob", PASSWORD, "member")
    carol = store.register_with_invite(store.create_invite("bob", "member"), "carol", PASSWORD)
    assert carol.role == "member"


def test_unknown_invite_code_rejected(tmp_path):
    store = Store(tmp_path / "s.db")
    with pytest.raises(ValueError):
        store.register_with_invite("NOTACODE", "alice", PASSWORD)


def test_failed_registration_keeps_invite_usable(tmp_path):
    store = Store(tmp_path / "s.db")
    store.create_user("bob", PASSWORD, "member")
    code = store.create_invite("bob", "newcomer")
    with pytest.raises(ValueError):
        store.register_with_invite(code, "bob", PASSWORD)  # name taken
    assert store.register_with_invite(code, "alice", PASSWORD).username == "alice"


def test_open_invites_lists_only_unused(tmp_path):
    store = Store(tmp_path / "s.db")
    store.create_user("bob", PASSWORD, "member")
    used = store.create_invite("bob", "newcomer")
    unused = store.create_invite("bob", "newcomer")
    store.register_with_invite(used, "alice", PASSWORD)
    assert [i.code for i in store.open_invites()] == [unused]


def test_questions_record_who_asked_and_answered(tmp_path, snap, good_draft):
    store = Store(tmp_path / "s.db")
    map_id = store.save_map(snap, good_draft, validate(good_draft, snap))
    qid = store.ask(map_id, "b", "b 做什麼？", asked_by="alice")
    store.answer(qid, "處理資料。", answered_by="bob")
    q = store.questions(map_id, "b")[0]
    assert (q.asked_by, q.answered_by) == ("alice", "bob")


def test_old_database_gains_question_author_columns(tmp_path):
    db = tmp_path / "old.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE questions (id INTEGER PRIMARY KEY AUTOINCREMENT, map_id INTEGER NOT NULL,"
                     " module_id TEXT NOT NULL, text TEXT NOT NULL, asked_at TEXT NOT NULL, answer TEXT,"
                     " answered_at TEXT)")
        conn.execute("INSERT INTO questions (map_id, module_id, text, asked_at) VALUES (1, 'b', '舊問題', 'x')")
    store = Store(db)
    q = store.questions(1)[0]
    assert (q.text, q.asked_by) == ("舊問題", None)


# --- App ---------------------------------------------------------------------------------------


def test_first_run_creates_existing_member(app_env):
    at = fresh_app()
    assert not at.exception
    assert all(b.key != "generate" for b in at.button)
    at.text_input(key="setup-username").input("bob")
    at.text_input(key="setup-password").input(PASSWORD)
    at.button(key="setup-btn").click().run()
    assert not at.exception
    assert Store(app_env).authenticate("bob", PASSWORD).role == "member"
    assert any("產生新地圖" in h.value for h in at.subheader)


def test_setup_form_gone_once_a_user_exists(accounts):
    at = fresh_app()
    keys = {w.key for w in at.text_input}
    assert "setup-username" not in keys and "login-username" in keys


def test_logged_out_sees_no_map_and_no_role_switch(accounts):
    at = fresh_app()
    assert not at.exception
    assert len(at.radio) == 0 and len(at.sidebar.radio) == 0
    assert "處理資料。" not in page_text(at)
    assert all(b.key not in ("generate", "load-demo") for b in at.button)


def test_wrong_password_stays_logged_out(accounts):
    at = login(fresh_app(), "bob", "wrong-password")
    assert not at.exception
    assert "帳號或密碼錯誤" in " ".join(e.value for e in at.error)
    assert "處理資料。" not in page_text(at)


def test_bob_account_gets_review_controls(accounts):
    at = login(fresh_app(), "bob")
    assert not at.exception
    assert any(b.key == "confirm-m:b:purpose" for b in at.button)
    assert "負責接收輸入並呼叫 b。" in page_text(at)  # flagged claim still visible to Bob
    assert all(t.key != "ask-b" for t in at.text_area)


def test_alice_account_cannot_review(accounts):
    at = login(fresh_app(), "alice")
    assert not at.exception
    assert not any(b.key and b.key.startswith(("confirm-", "edit-", "flag-", "invite-")) for b in at.button)
    assert all(b.key != "generate" for b in at.button)
    assert "負責接收輸入並呼叫 b。" not in page_text(at)
    assert any(t.key == "ask-b" for t in at.text_area)


def test_sidebar_shows_who_is_logged_in_and_logout(accounts):
    at = login(fresh_app(), "alice")
    sidebar = " ".join(m.value for m in at.sidebar.markdown)
    assert "alice" in sidebar and "新成員" in sidebar
    at.sidebar.button(key="logout-btn").click().run()
    assert not at.exception
    assert any(w.key == "login-username" for w in at.text_input)
    assert "處理資料。" not in page_text(at)


def test_invite_flow_end_to_end(accounts):
    store, _ = accounts
    bob = login(fresh_app(), "bob")
    bob.button(key="invite-btn").click().run()
    assert not bob.exception
    code = store.open_invites()[-1].code
    assert code in " ".join(c.value for c in bob.code)

    newbie = fresh_app()
    newbie.text_input(key="register-code").input(code)
    newbie.text_input(key="register-username").input("dave")
    newbie.text_input(key="register-password").input(PASSWORD)
    newbie.button(key="register-btn").click().run()
    assert not newbie.exception
    assert store.authenticate("dave", PASSWORD).role == "newcomer"
    assert any(t.key == "ask-b" for t in newbie.text_area)  # logged in straight away

    again = fresh_app()
    again.text_input(key="register-code").input(code)
    again.text_input(key="register-username").input("eve")
    again.text_input(key="register-password").input(PASSWORD)
    again.button(key="register-btn").click().run()
    assert "邀請碼" in " ".join(e.value for e in again.error)
    assert store.authenticate("eve", PASSWORD) is None


def test_question_and_answer_show_names(accounts):
    store, map_id = accounts
    alice = login(fresh_app(), "alice")
    alice.text_area(key="ask-b").input("b 會被誰呼叫？").run()
    alice.button(key="ask-btn-b").click().run()
    q = store.questions(map_id, "b")[0]
    assert q.asked_by == "alice"

    bob = login(fresh_app(), "bob")
    bob.text_area(key=f"ans-{q.id}").input("a 會呼叫它。").run()
    bob.button(key=f"ans-btn-{q.id}").click().run()
    assert store.questions(map_id, "b")[0].answered_by == "bob"

    text = page_text(login(fresh_app(), "alice"))
    assert "alice" in text and "bob" in text and "a 會呼叫它。" in text


# --- Staying logged in across a page reload (login cookie; nothing in the URL) --------------------------


def test_session_token_round_trip(tmp_path):
    store = Store(tmp_path / "s.db")
    store.create_user("bob", PASSWORD, "member")
    token = store.create_session("bob")
    assert store.user_for_session(token).username == "bob"
    assert store.user_for_session("not-a-token") is None
    store.delete_session(token)
    assert store.user_for_session(token) is None


def test_expired_session_rejected(tmp_path):
    store = Store(tmp_path / "s.db")
    store.create_user("bob", PASSWORD, "member")
    assert store.user_for_session(store.create_session("bob", days=-1)) is None


def test_session_token_not_stored_in_plain_text(tmp_path):
    db = tmp_path / "s.db"
    store = Store(db)
    store.create_user("bob", PASSWORD, "member")
    token = store.create_session("bob")
    assert token.encode() not in db.read_bytes()


def app_html(at: AppTest) -> str:
    return " ".join(h.value for h in at.html)


def cookie_token(at: AppTest) -> str:
    """The token the page writes into the login cookie."""
    match = re.search(r"onboarding_session=([A-Za-z0-9_-]+);", app_html(at))
    assert match, "no login cookie written"
    return match.group(1)


def with_cookie(monkeypatch, token: str | None) -> None:
    """Stand in for the browser sending the cookie (AppTest cannot send cookies)."""
    monkeypatch.setattr("onboarding_map.session_cookie.read_token", lambda: token)


def test_login_keeps_token_out_of_url(accounts):
    store, _ = accounts
    at = login(fresh_app(), "bob")
    assert "session" not in at.query_params
    assert store.user_for_session(cookie_token(at)).username == "bob"


def test_cookie_keeps_login_across_reload(accounts, monkeypatch):
    store, _ = accounts
    with_cookie(monkeypatch, store.create_session("alice"))
    at = fresh_app()
    assert not at.exception
    assert any(t.key == "ask-b" for t in at.text_area)
    assert "alice" in " ".join(m.value for m in at.sidebar.markdown)


def test_registration_also_sets_cookie(accounts):
    store, _ = accounts
    code = store.create_invite("bob", "newcomer")
    at = fresh_app()
    at.text_input(key="register-code").input(code)
    at.text_input(key="register-username").input("dave")
    at.text_input(key="register-password").input(PASSWORD)
    at.button(key="register-btn").click().run()
    assert store.user_for_session(cookie_token(at)).username == "dave"


def test_shared_map_link_asks_for_login(accounts):
    """Shen's review on #30: a link copied from Bob's address bar must not log the receiver in as Bob."""
    _, map_id = accounts
    at = AppTest.from_file(APP, default_timeout=60)
    at.query_params["map"] = str(map_id)
    at.run()
    assert not at.exception
    assert any(w.key == "login-username" for w in at.text_input)
    assert "處理資料。" not in page_text(at)


def test_token_in_url_is_ignored_and_removed(accounts):
    store, _ = accounts
    at = AppTest.from_file(APP, default_timeout=60)
    at.query_params["session"] = store.create_session("bob")  # a link from the earlier version of this PR
    at.run()
    assert any(w.key == "login-username" for w in at.text_input)
    assert "session" not in at.query_params


def test_logout_ends_session_and_clears_cookie(accounts):
    store, _ = accounts
    at = login(fresh_app(), "bob")
    token = cookie_token(at)
    at.sidebar.button(key="logout-btn").click().run()
    assert store.user_for_session(token) is None
    assert "Max-Age=0" in app_html(at)
    assert any(w.key == "login-username" for w in at.text_input)


def test_bad_cookie_shows_login_and_clears_cookie(accounts, monkeypatch):
    with_cookie(monkeypatch, "forged-token")
    at = fresh_app()
    assert not at.exception
    assert any(w.key == "login-username" for w in at.text_input)
    assert "處理資料。" not in page_text(at)
    assert "Max-Age=0" in app_html(at)


def test_sidebar_says_link_is_safe_to_share(accounts):
    at = login(fresh_app(), "bob")
    assert "不含登入" in " ".join(c.value for c in at.sidebar.caption)


def test_cookie_script_only_takes_url_safe_tokens():
    from onboarding_map import session_cookie

    assert "onboarding_session=abc_-1;" in session_cookie.set_cookie_html("abc_-1")
    with pytest.raises(ValueError):
        session_cookie.set_cookie_html("x'; alert(1); '")
