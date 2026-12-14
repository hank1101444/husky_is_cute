"""Streamlit UI. Run: streamlit run src/onboarding_map/app.py

Two roles share one running app and one SQLite DB:
- Bob (existing member): generates a map, reviews each claim, answers questions.
- Alice (new member): reads the map in the suggested order, asks questions on a module.

The role comes from the logged-in account. The first account is created on the first run and is an
existing member; everyone else joins with a one-time invite code from an existing member.
"""

from __future__ import annotations

import html
import os
import re
from urllib.parse import quote

import streamlit as st

from onboarding_map import demo, github_fetcher, mapper, session_cookie
from onboarding_map.config import load_settings
from onboarding_map.models import Claim, DraftModule, User
from onboarding_map.store import LoadedMap, Store

ROLE_BOB = "既有成員"
ROLE_ALICE = "新成員"
DEMO_TAG = "（示範）"  # issue #24: marks sample maps in the sidebar selector
ROLE_OF_ACCOUNT = {"member": ROLE_BOB, "newcomer": ROLE_ALICE}
USER_KEY = "user"
TOKEN_KEY = "session-token"  # this browser session's login token (also in the login cookie)
COOKIE_ACTION_KEY = "cookie-action"  # ("set", token) or ("clear", None), written to the page once
LEGACY_SESSION_PARAM = "session"  # an earlier draft of #30 put the token in the URL; such links are ignored
MAP_PARAM = "map"  # URL query parameter holding the selected map, so a reload keeps it
REFRESH = "3s"  # how often Q&A re-reads the database, so the other person's writes show up
STATUS_LABEL = {"inferred": "推論", "verified": "已確認", "flagged": "已標記錯誤"}
STATUS_ICON = {"inferred": "🟡", "verified": "✅", "flagged": "⛔"}
ROLE_GUIDE = {
    ROLE_BOB: (
        "**你是既有成員**：AI 先畫好了這份地圖，請逐條檢查。點「來源」看 AI 的根據 → 對的按 **確認**、"
        "不準確的按 **修改** 改寫、錯的按 **標記錯誤**（新成員就看不到這條）。"
        "「無紀錄的理由」表示 AI 在它讀到的資料裡沒找到寫下的原因（可能真的沒寫，也可能漏看）；"
        "如果你知道，按修改把原因寫進去。"
        "新成員的提問會出現在「待回答的問題」。"
    ),
    ROLE_ALICE: (
        "**你是新成員**：這是這個專案的導覽地圖，先照「從這裡開始」的順序讀。"
        "🟡 推論＝AI 推測、還沒人確認，不是警告；✅ 已確認＝既有成員檢查過。每條都可以點「來源」看原始資料。"
        "看到「無紀錄的理由」，表示 AI 在它讀到的 repo 資料裡沒找到寫下的原因；它只讀最近的 PR、issue 和 commit，"
        "也可能漏看，所以不代表原因一定不存在。可以在問答框請既有成員補上或確認。"
        "看不懂的地方，在該模組底下的問答框提問，既有成員回答後會留在地圖上。"
    ),
}
READING_ANCHOR = "onboarding-reading-order"
MODULES_ANCHOR = "onboarding-modules"
# Styles only the sidebar page index (.onboarding-page-index) and its scroll targets.
PAGE_INDEX_CSS = """
.onboarding-page-index { font-size: 0.9rem; line-height: 1.4; }
.onboarding-page-index .opi-panel {
  border: 1px solid rgba(128, 128, 128, 0.3); border-radius: 12px; padding: 0.4rem;
}
.onboarding-page-index summary {
  list-style: none; display: flex; align-items: center; gap: 0.5rem; cursor: pointer;
  padding: 0.45rem 0.55rem; border-radius: 8px; font-weight: 600; color: inherit;
}
.onboarding-page-index summary::-webkit-details-marker { display: none; }
.onboarding-page-index summary::marker { content: ""; }
.onboarding-page-index .opi-chevron {
  flex: none; width: 0.42rem; height: 0.42rem; margin: 0 0.15rem;
  border-right: 2px solid currentColor; border-bottom: 2px solid currentColor;
  opacity: 0.65; transform: rotate(-45deg); transition: transform 0.15s ease;
}
.onboarding-page-index details[open] > summary > .opi-chevron { transform: rotate(45deg); }
.onboarding-page-index .opi-title { flex: 1 1 auto; min-width: 0; }
.onboarding-page-index .opi-badge {
  flex: none; min-width: 1.4rem; padding: 0.15rem 0.45rem; border-radius: 999px; text-align: center;
  font-size: 0.75rem; font-weight: 600; background: rgba(128, 128, 128, 0.18);
}
.onboarding-page-index .opi-body { display: flex; flex-direction: column; gap: 2px; padding-top: 0.15rem; }
.onboarding-page-index a.opi-link,
.onboarding-page-index a.opi-link:visited {
  display: block; padding: 0.5rem 0.6rem 0.5rem 1.65rem; border-radius: 8px;
  color: inherit; text-decoration: none; overflow-wrap: anywhere;
}
.onboarding-page-index summary:hover,
.onboarding-page-index a.opi-link:hover { background: rgba(28, 131, 225, 0.1); color: inherit; }
.onboarding-page-index a.opi-link:focus-visible,
.onboarding-page-index summary:focus-visible { outline: 2px solid #1c83e1; outline-offset: 1px; }
.onboarding-page-index .opi-modules {
  list-style: none; margin: 0.1rem 0 0 1.2rem; padding: 0 0 0 0.35rem; font-size: inherit; line-height: inherit;
  border-left: 1px solid rgba(128, 128, 128, 0.3);
}
.onboarding-page-index .opi-modules li { margin: 0; padding: 0; font-size: inherit; line-height: inherit; }
.onboarding-page-index .opi-modules a.opi-link { padding-left: 0.6rem; }
.onboarding-page-index .opi-note { margin: 0; padding: 0.4rem 0.6rem 0.4rem 1.65rem; opacity: 0.75; }
.onboarding-page-index-target, #onboarding-reading-order, #onboarding-modules { scroll-margin-top: 4.5rem; }
"""


def source_links(m: LoadedMap, source_ids: list[str]) -> str:
    links = []
    for sid in source_ids:
        if sid.startswith("file:"):
            # Percent-encode the path (spaces, parentheses, '#', non-ASCII) but keep '/' separators.
            path = quote(sid[5:], safe="/")
            links.append(f"[{sid}]({m.snapshot.url}/blob/{m.snapshot.default_branch}/{path})")
        elif (src := m.snapshot.source(sid)) is not None:
            links.append(f"[{sid}]({src.url})")
        else:
            links.append(f"`{sid}`")
    return "來源：" + ("、".join(links) if links else "（無）")


def provenance_label(claim: Claim) -> str:
    """Issue #23: tell readers a person rewrote this claim."""
    return " · ✍️ 人工修改" if claim.human_edited else ""


def original_text_note(claim: Claim) -> str | None:
    """Issue #23: the AI's original wording, shown to the existing member only."""
    return f"原本 AI 寫的：{claim.ai_text}" if claim.human_edited else None


def render_claim(store: Store, m: LoadedMap, claim: Claim, role: str) -> None:
    st.markdown(f"{STATUS_ICON[claim.status]} **{STATUS_LABEL[claim.status]}**{provenance_label(claim)} · {claim.text}")
    st.caption(source_links(m, claim.source_ids))
    if not claim.valid:
        st.warning("⚠ 來源有問題：" + "；".join(claim.problems))
    if role != ROLE_BOB:
        return
    note = original_text_note(claim)
    if note:
        st.caption(note)
    edit_key = f"editing-{m.map_id}-{claim.id}"
    cols = st.columns([1, 1, 1, 6])
    if cols[0].button("確認", key=f"confirm-{claim.id}"):
        store.review_claim(m.map_id, claim.id, "confirm")
        st.rerun()
    if cols[1].button("修改", key=f"edit-{claim.id}"):
        st.session_state[edit_key] = True
    if cols[2].button("標記錯誤", key=f"flag-{claim.id}"):
        store.review_claim(m.map_id, claim.id, "flag")
        st.rerun()
    if st.session_state.get(edit_key):
        new_text = st.text_area("修改內容", value=claim.text, key=f"edit-text-{claim.id}")
        if st.button("儲存", key=f"save-{claim.id}"):
            if new_text.strip():
                store.review_claim(m.map_id, claim.id, "edit", new_text)
                st.session_state[edit_key] = False
                st.rerun()
            else:
                st.error("修改內容不能是空的")


def visible(claims: list[Claim], role: str) -> list[Claim]:
    return claims if role == ROLE_BOB else [c for c in claims if c.status != "flagged"]


def module_anchors(m: LoadedMap) -> list[str]:
    """Deterministic, unique HTML ids for the module targets of this map.

    The position makes each id unique; the ASCII part of the module id only helps readability.
    """
    anchors = []
    for i, module in enumerate(m.draft.modules, start=1):
        safe = re.sub(r"[^A-Za-z0-9]+", "-", module.id).strip("-")[:40]
        anchors.append(f"onboarding-map{m.map_id}-module{i}" + (f"-{safe}" if safe else ""))
    return anchors


def module_index_labels(modules: list[DraftModule]) -> list[str]:
    """Index labels: the module name, plus its id when the name repeats; the id when the name is blank."""
    names = [mod.name.strip() for mod in modules]
    labels = []
    for mod, name in zip(modules, names):
        if not name:
            labels.append(mod.id)
        elif names.count(name) > 1:
            labels.append(f"{name}（{mod.id}）")
        else:
            labels.append(name)
    return labels


def page_index_html(m: LoadedMap) -> str:
    """Sidebar page index: two native <details> levels; summaries only toggle, links only navigate."""
    def link(anchor: str, label: str) -> str:
        return f'<a class="opi-link" href="#{anchor}">{html.escape(label)}</a>'

    modules = m.draft.modules
    if modules:
        items = "".join(
            f"<li>{link(anchor, label)}</li>"
            for anchor, label in zip(module_anchors(m), module_index_labels(modules))
        )
        group = (
            '<details class="opi-group" open><summary><span class="opi-chevron" aria-hidden="true"></span>'
            f'<span class="opi-title">模組清單</span><span class="opi-badge">{len(modules)}</span></summary>'
            f'<ul class="opi-modules">{items}</ul></details>'
        )
    else:
        group = '<p class="opi-note">（沒有模組）</p>'
    return (
        f"<style>{PAGE_INDEX_CSS}</style>"
        '<nav class="onboarding-page-index" aria-label="頁面索引">'
        '<details class="opi-panel" open><summary><span class="opi-chevron" aria-hidden="true"></span>'
        '<span class="opi-title">頁面索引</span></summary>'
        f'<div class="opi-body">{link(READING_ANCHOR, "從這裡開始")}{link(MODULES_ANCHOR, "模組")}{group}</div>'
        "</details></nav>"
    )


def _dot_string(text: str) -> str:
    """A DOT double-quoted string: backslashes and quotes escaped, line breaks flattened."""
    return '"' + " ".join(text.replace("\\", "\\\\").replace('"', '\\"').splitlines()) + '"'


def relation_graph_dot(m: LoadedMap) -> str | None:
    """DOT source for the module relation graph, or None when the map has no modules.

    Nodes are the map's modules and link to their anchors. Each arrow is one DraftRelation, from the
    module to its target_module_id; its tooltip is the relation claim's current text. Relations whose
    claim is ⛔ flagged, whose target is not a module of this map, or that point at their own module
    are not drawn. 🟡 inferred arrows are dashed, ✅ verified ones solid.
    """
    modules = m.draft.modules
    if not modules:
        return None
    node = {mod.id: f"m{i}" for i, mod in enumerate(modules, start=1)}
    lines = [
        "digraph {",
        '  graph [rankdir=LR, bgcolor="transparent"];',
        '  node [shape=box, style="rounded,filled", fillcolor="#f0f2f6", color="#808495", fontcolor="#262730"];',
        '  edge [color="#808495"];',
    ]
    for mod, label, anchor in zip(modules, module_index_labels(modules), module_anchors(m)):
        lines.append(f"  {node[mod.id]} [label={_dot_string(label)}, URL={_dot_string('#' + anchor)}, "
                     f'target="_self", tooltip={_dot_string(f"跳到「{label}」")}];')
    for mod in modules:
        # The mapper writes one relation claim per DraftRelation, in order (store reads them back by rowid).
        claims = [c for c in m.claims if c.kind == "relation" and c.module_id == mod.id]
        for rel, claim in zip(mod.relations, claims):
            target = rel.target_module_id
            if claim.status == "flagged" or target not in node or target == mod.id:
                continue
            style = "solid" if claim.status == "verified" else "dashed"
            lines.append(f"  {node[mod.id]} -> {node[target]} [style={style}, tooltip={_dot_string(claim.text)}];")
    lines.append("}")
    return "\n".join(lines)


def render_relation_graph(m: LoadedMap) -> None:
    dot = relation_graph_dot(m)
    if dot is None:
        return
    st.subheader("模組關係")
    # Arrows follow the direction the map records a relation, which may run against the data flow (#31).
    st.caption("箭頭從一個模組指向地圖說它有關聯的模組，方向不一定是資料流向，要看理由："
               "滑鼠移到箭頭上看理由。虛線 🟡 推論、實線 ✅ 已確認，⛔ 已標記錯誤的關係不畫。點模組跳到它的說明。")
    st.graphviz_chart(dot)


def render_reading_order(store: Store, m: LoadedMap, role: str) -> None:
    st.subheader("從這裡開始", anchor=READING_ANCHOR)
    reading = visible([c for c in m.claims if c.kind == "reading"], role)
    if not reading:
        st.markdown("（沒有建議的閱讀順序）")
    for claim in reading:
        render_claim(store, m, claim, role)


def render_module(store: Store, m: LoadedMap, module: DraftModule, role: str, anchor: str) -> None:
    # Index target sits before the expander header, so a collapsed module can still be located.
    st.html(f'<div id="{anchor}" class="onboarding-page-index-target"></div>')
    with st.expander(f"{module.name}（{module.id}）", expanded=True):
        bad = set(m.invalid_key_files.get(module.id, []))
        files = [f"`{f}`" + (" ⚠ 不在檔案清單中" if f in bad else "") for f in module.key_files]
        st.markdown("關鍵檔案：" + ("、".join(files) if files else "（無）"))
        for claim in visible([c for c in m.claims if c.module_id == module.id], role):
            render_claim(store, m, claim, role)

        st.markdown("**問答**")
        render_module_questions(store, m.map_id, module.id)
        if role == ROLE_ALICE:
            box = f"ask-{module.id}"
            st.text_area("你的問題", key=box)
            st.button("在這個模組提問", key=f"ask-btn-{module.id}", on_click=_submit_question,
                      args=(store, m.map_id, module.id, box, current_user().username))
            note = st.session_state.pop(f"{box}-note", None)
            if note == "sent":
                st.success("已送出，既有成員回答後會顯示在這裡")
            elif note == "empty":
                st.error("問題不能是空的")


@st.fragment(run_every=REFRESH)
def render_module_questions(store: Store, map_id: int, module_id: str) -> None:
    """Re-reads on a timer, so a new question or answer from the other person appears without a click."""
    for q in store.questions(map_id, module_id):
        st.markdown(f"❓ {by(q.asked_by)}{q.text}")
        st.markdown(f"💬 {by(q.answered_by)}{q.answer}" if q.answer else "（等待既有成員回答）")


def by(username: str | None) -> str:
    """Prefix naming who wrote a question or answer; questions from before accounts have no name."""
    return f"**{username}**：" if username else ""


def _submit_question(store: Store, map_id: int, module_id: str, box: str, username: str) -> None:
    """Button callback: runs before the rerun, so the question shows and the box can be cleared."""
    text = st.session_state.get(box, "")
    if text.strip():
        store.ask(map_id, module_id, text, asked_by=username)
        st.session_state[box] = ""
        st.session_state[f"{box}-note"] = "sent"
    else:
        st.session_state[f"{box}-note"] = "empty"


def render_generator(store: Store, settings) -> None:
    st.subheader("產生新地圖")
    url = st.text_input("GitHub repo 網址", key="repo_url", placeholder="https://github.com/owner/repo")
    cols = st.columns([1, 2, 5])
    if cols[1].button("載入示範地圖（不需 API key）", key="load-demo"):
        _load_demo(store)
    if not cols[0].button("產生地圖", key="generate"):
        return
    # Check the URL first: a missing API key should not hide a URL the user can fix right away.
    if not url.strip():
        st.error("請先輸入 GitHub repo 網址")
        return
    try:
        github_fetcher.parse_repo_url(url)
    except github_fetcher.InvalidRepoUrl as exc:
        st.error(str(exc))
        return
    if not os.getenv("ANTHROPIC_API_KEY"):
        st.error("尚未設定 ANTHROPIC_API_KEY，請在 .env 填入金鑰後重新啟動，或按「載入示範地圖」先試用")
        return
    status = st.status("步驟 1/3：讀取 GitHub 資料…", expanded=True)
    try:
        with status:
            snapshot = github_fetcher.fetch_snapshot(url, token=settings.github_token, progress=st.write)
            st.write(f"讀到 {len(snapshot.tree)} 個檔案、{len(snapshot.sources)} 筆來源")
            status.update(label="步驟 2/3：Claude 產生地圖中（小 repo 約 20 秒，大 repo 可能 1–2 分鐘）…")
            st.write(f"送出給 {settings.anthropic_model}，等待回應…")
            draft = mapper.draft_map(snapshot, model=settings.anthropic_model)
            status.update(label="步驟 3/3：驗證來源並儲存…")
            result = mapper.validate(draft, snapshot)
            map_id = store.save_map(snapshot, draft, result)
            status.update(label="完成", state="complete")
    except (github_fetcher.GitHubError, mapper.MapperError) as exc:
        status.update(label="失敗", state="error")
        st.error(str(exc))
        return
    # The sidebar selectbox (key "map_id") already exists in this run; hand the id over via another key.
    st.session_state["select_map_id"] = map_id
    st.rerun()


def _load_demo(store: Store) -> None:
    """Save the predefined sample map and select it. No Claude or GitHub call; validation runs locally."""
    snapshot, draft = demo.demo_snapshot(), demo.demo_draft()
    st.session_state["select_map_id"] = store.save_map(snapshot, draft, mapper.validate(draft, snapshot))
    st.rerun()


def render_bob_extras(store: Store, m: LoadedMap) -> None:
    render_open_questions(store, m.map_id, {mod.id: mod.name for mod in m.draft.modules})


@st.fragment(run_every=REFRESH)
def render_open_questions(store: Store, map_id: int, names: dict[str, str]) -> None:
    """Stats and unanswered questions; re-reads on a timer so new questions appear without a click."""
    s = store.stats(map_id)
    cols = st.columns(3)
    cols[0].metric("未修改即接受", f"{s.accepted_without_edit} / {s.total}")
    cols[1].metric("檢查時間（分鐘）", "—" if s.review_minutes is None else f"{s.review_minutes:.1f}")
    cols[2].metric("提問數", s.questions)

    st.subheader("待回答的問題")
    open_qs = [q for q in store.questions(map_id) if not q.answer]
    if not open_qs:
        st.markdown("（目前沒有待回答的問題）")
    for q in open_qs:
        asker = f"（{q.asked_by} 問）" if q.asked_by else ""
        st.markdown(f"❓ **{names.get(q.module_id, q.module_id)}**{asker}：{q.text}")
        answer = st.text_area("回答", key=f"ans-{q.id}")
        if st.button("送出回答", key=f"ans-btn-{q.id}"):
            if answer.strip():
                store.answer(q.id, answer, answered_by=current_user().username)
                st.rerun()
            else:
                st.error("回答不能是空的")


def render_invites(store: Store, user: User) -> None:
    st.subheader("邀請成員")
    st.caption("產生一次性的邀請碼給新成員；對方在登入頁的「用邀請碼註冊」輸入後，就會以新成員身分加入。")
    cols = st.columns([2, 1, 4])
    invite_role = cols[0].selectbox("對方的角色", ["newcomer", "member"], key="invite-role",
                                    format_func=ROLE_OF_ACCOUNT.get)
    if cols[1].button("產生邀請碼", key="invite-btn"):
        st.session_state["new-invite"] = store.create_invite(user.username, invite_role)
    if code := st.session_state.get("new-invite"):
        st.code(code, language=None)
    pending = store.open_invites()
    if pending:
        st.caption("尚未使用的邀請碼：" + "、".join(f"{i.code}（{ROLE_OF_ACCOUNT[i.role]}）" for i in pending))


# --- Login ---------------------------------------------------------------------------------------
# Callbacks run before the next script run, so they can clear the password boxes and log in or out.


def current_user() -> User | None:
    return st.session_state.get(USER_KEY)


def restore_session(store: Store) -> None:
    """After a page reload session_state is empty; log back in from the login cookie.

    The URL never carries the login, so a link copied from the address bar is safe to share.
    """
    if LEGACY_SESSION_PARAM in st.query_params:
        del st.query_params[LEGACY_SESSION_PARAM]
    if current_user() is not None:
        return
    token = session_cookie.read_token()
    if not token:
        return
    user = store.user_for_session(token)
    if user is None:
        st.session_state[COOKIE_ACTION_KEY] = ("clear", None)  # expired, logged out or forged
    else:
        st.session_state[USER_KEY] = user
        st.session_state[TOKEN_KEY] = token


def _start_session(store: Store, user: User) -> None:
    token = store.create_session(user.username)
    st.session_state[USER_KEY] = user
    st.session_state[TOKEN_KEY] = token
    st.session_state[COOKIE_ACTION_KEY] = ("set", token)


def write_cookie_action() -> None:
    """Run the pending cookie change in the browser, once."""
    action = st.session_state.pop(COOKIE_ACTION_KEY, None)
    if action is None:
        return
    kind, token = action
    page = session_cookie.set_cookie_html(token) if kind == "set" else session_cookie.clear_cookie_html()
    st.html(page, unsafe_allow_javascript=True)


def _log_in(store: Store) -> None:
    user = store.authenticate(st.session_state.get("login-username", ""), st.session_state.get("login-password", ""))
    st.session_state["login-password"] = ""
    if user is None:
        st.session_state["auth-error"] = "帳號或密碼錯誤"
    else:
        _start_session(store, user)


def _register(store: Store) -> None:
    try:
        user = store.register_with_invite(st.session_state.get("register-code", ""),
                                          st.session_state.get("register-username", ""),
                                          st.session_state.get("register-password", ""))
    except ValueError as exc:
        st.session_state["auth-error"] = str(exc)
    else:
        _start_session(store, user)
    st.session_state["register-password"] = ""


def _set_up_first_member(store: Store) -> None:
    try:
        if store.has_users():  # someone finished setup in another window first
            raise ValueError("已經有帳號了，請登入")
        user = store.create_user(st.session_state.get("setup-username", ""),
                                 st.session_state.get("setup-password", ""), "member")
    except ValueError as exc:
        st.session_state["auth-error"] = str(exc)
    else:
        _start_session(store, user)
    st.session_state["setup-password"] = ""


def _log_out(store: Store) -> None:
    if token := st.session_state.get(TOKEN_KEY):
        store.delete_session(token)
    st.session_state[COOKIE_ACTION_KEY] = ("clear", None)
    for key in (USER_KEY, TOKEN_KEY, "new-invite", "map_id"):
        st.session_state.pop(key, None)


def render_login(store: Store) -> None:
    st.title("新成員 Onboarding Map")
    if not store.has_users():
        st.info("第一次使用：請建立第一個**既有成員**帳號。之後的成員都用既有成員產生的邀請碼加入。")
        st.text_input("帳號", key="setup-username")
        st.text_input("密碼（至少 8 個字元）", type="password", key="setup-password")
        st.button("建立帳號", key="setup-btn", on_click=_set_up_first_member, args=(store,))
    else:
        login_tab, register_tab = st.tabs(["登入", "用邀請碼註冊"])
        with login_tab:
            st.text_input("帳號", key="login-username")
            st.text_input("密碼", type="password", key="login-password")
            st.button("登入", key="login-btn", on_click=_log_in, args=(store,))
        with register_tab:
            st.text_input("邀請碼（向既有成員索取）", key="register-code")
            st.text_input("帳號", key="register-username")
            st.text_input("密碼（至少 8 個字元）", type="password", key="register-password")
            st.button("註冊並登入", key="register-btn", on_click=_register, args=(store,))
    if error := st.session_state.pop("auth-error", None):
        st.error(error)


def main() -> None:
    st.set_page_config(page_title="Onboarding Map", page_icon="🗺️", layout="wide")
    settings = load_settings()
    store = Store(settings.db_path)

    restore_session(store)
    write_cookie_action()
    user = current_user()
    if user is None:
        render_login(store)
        return
    role = ROLE_OF_ACCOUNT[user.role]
    st.sidebar.markdown(f"目前登入：**{user.username}**（{role}）")
    st.sidebar.button("登出", key="logout-btn", on_click=_log_out, args=(store,))
    st.sidebar.caption("網址只含地圖編號、不含登入資訊，可以直接複製分享；對方要用自己的帳號登入。")
    maps = store.list_maps()
    map_id = None
    if "select_map_id" in st.session_state:
        st.session_state["map_id"] = st.session_state.pop("select_map_id")
    elif "map_id" not in st.session_state and str(st.query_params.get(MAP_PARAM, "")).isdigit():
        st.session_state["map_id"] = int(st.query_params[MAP_PARAM])  # page reload: restore from the URL
    if maps:
        demo_ids = store.demo_map_ids()
        # The tag goes first: the sidebar cuts long labels off at the end, which hid it there.
        labels = {mid: (DEMO_TAG if mid in demo_ids else "") + f"#{mid} · {url} · {created[:16].replace('T', ' ')}"
                  for mid, url, created in maps}
        if st.session_state.get("map_id") not in labels:
            st.session_state["map_id"] = maps[0][0]
        map_id = st.sidebar.selectbox("地圖", list(labels), format_func=labels.get, key="map_id")
        st.query_params[MAP_PARAM] = str(map_id)
    else:
        st.sidebar.markdown("尚無地圖")
    m = store.load_map(map_id) if map_id is not None else None
    if m is not None:
        st.sidebar.html(page_index_html(m))

    st.title("新成員 Onboarding Map")
    st.info(ROLE_GUIDE[role])
    if role == ROLE_BOB:
        render_generator(store, settings)
        render_invites(store, user)
    if m is None:
        if role == ROLE_ALICE:
            st.info("還沒有地圖，請既有成員先產生一份。")
        return

    st.markdown(f"### {m.repo_url}")
    if m.snapshot.demo:
        st.warning("這是示範資料：地圖內容是預先寫好的範例，不是 Claude 即時產生的。你的確認、修改和問答仍會照常儲存。")
    for kind, note in m.snapshot.truncation.items():
        st.info(f"資料不完整（{kind}）：{note}")
    st.caption("每條說法都由 AI 推論並附上來源；🟡 推論、✅ 已確認、⛔ 已標記錯誤。")
    if role == ROLE_BOB:
        render_bob_extras(store, m)
    render_reading_order(store, m, role)
    render_relation_graph(m)
    st.subheader("模組", anchor=MODULES_ANCHOR)
    if not m.draft.modules:
        st.markdown("（沒有模組）")
    for module, anchor in zip(m.draft.modules, module_anchors(m)):
        render_module(store, m, module, role, anchor)


main()
