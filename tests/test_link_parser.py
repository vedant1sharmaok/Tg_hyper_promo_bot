import pytest
from utils.link_parser import parse_group_ref, extract_group_refs, normalize_group_list, parse_post_link

@pytest.mark.parametrize("text,kind,value", [
    ("@my_group", "username", "my_group"), ("my_group", "username", "my_group"),
    ("https://t.me/my_group", "username", "my_group"), ("t.me/my_group", "username", "my_group"),
    ("telegram.me/my_group", "username", "my_group"), ("https://t.me/s/my_group", "username", "my_group"),
    ("https://t.me/my_group/123", "username", "my_group"), ("tg://resolve?domain=my_group", "username", "my_group"),
    ("https://t.me/+AbCdEfGhIjKlMn", "invite", "AbCdEfGhIjKlMn"), ("+AbCdEfGhIjKlMn", "invite", "AbCdEfGhIjKlMn"),
    ("https://t.me/joinchat/AbCdEfGhIjKlMn", "invite", "AbCdEfGhIjKlMn"),
    ("tg://join?invite=AbCdEfGhIjKlMn", "invite", "AbCdEfGhIjKlMn"),
    ("https://t.me/c/1234567890/55", "private_post", "1234567890"),
    ("-1001234567890", "numeric", "-1001234567890"),
    ("https://t.me/addstickers/Pack", "invalid", None), ("not.me/abcdef", "invalid", None),
])
def test_parse(text, kind, value):
    r = parse_group_ref(text)
    assert r.kind == kind
    if value: assert r.value == value

def test_sentence_words_are_not_usernames():
    refs = extract_group_refs("Join these groups please: @alpha_group https://t.me/beta_group (dupe)")
    assert [r.value for r in refs if r.kind == "username"] == ["alpha_group", "beta_group"]

def test_one_per_line_bare_names_ok_and_dedupe():
    refs = extract_group_refs("alpha_group\nbeta_group\n3. gamma_group\n@ALPHA_GROUP")
    assert [r.value for r in refs] == ["alpha_group", "beta_group", "gamma_group"]

def test_normalize():
    good, bad = normalize_group_list("@alpha_group, https://t.me/+AbCdEfGhIjKlMn, junk!!, -1001234567890")
    assert good == ["@alpha_group", "https://t.me/+AbCdEfGhIjKlMn", "-1001234567890"] and bad == ["junk!!"]

def test_post_links():
    assert parse_post_link("https://t.me/chan/5/123").msg_id == 123
    p = parse_post_link("https://t.me/c/1234567890/55")
    assert p.private and p.chat == -1001234567890
    assert parse_post_link("t.me/addstickers/12345") is None
