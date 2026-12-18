"""Quality tests against a local copy of the globalgatecustoms.com structure.

The fixtures in tests/fixtures/ggc mirror the real site's markup (checkbox
checklist form, enquiry form with honeypot, live duty estimator, header with a
split call-to-action). No network: pages are loaded from file:// URLs.
"""

import re
from pathlib import Path

import pytest

from webmcp_gen.extract import extract_page
from webmcp_gen.analyze import (
    analyze_without_llm, unique_tool_name, _infer_tool_name, _phrase_to_name,
)
from webmcp_gen.execute import WebExecutor
from webmcp_gen.extract import InteractiveElement

FIX = Path(__file__).parent / "fixtures" / "ggc"


def url(name: str) -> str:
    return (FIX / f"{name}.html").resolve().as_uri()


async def tools_for(name: str) -> dict:
    ex = await extract_page(url(name), stealth=False)
    return {t["name"]: t for t in analyze_without_llm(ex)["tools"]}


# ---- 1. fields: groups, fieldsets, form= attribute, honeypots -------------

class TestFieldExtraction:
    async def test_checkbox_group_is_one_array_field_with_all_options(self):
        tools = await tools_for("index")
        props = tools["sendPreAlert"]["parameters"]["properties"]
        assert list(props) == ["doc"]
        doc = props["doc"]
        assert doc["type"] == "array"
        assert len(doc["items"]["enum"]) == 4
        assert "Commercial invoice" in doc["items"]["enum"]
        # described by the question above the list, not a bare "boolean"
        assert "Tick what you hold" in doc["description"]
        assert doc["_selector"].startswith("#readiness ")

    async def test_enquiry_form_has_all_fields(self):
        tools = await tools_for("contact")
        props = tools["sendPreAlert"]["parameters"]["properties"]
        assert {"name", "company", "email", "mode", "service", "message"} <= set(props)
        assert tools["sendPreAlert"]["parameters"]["required"] == [
            "name", "email", "service", "message"]

    async def test_radio_group_collapses_to_enum_with_fieldset_legend(self):
        props = (await tools_for("contact"))["sendPreAlert"]["parameters"]["properties"]
        mode = props["mode"]
        assert mode["type"] == "string"
        assert mode["enum"] == ["sea", "air"]
        assert "Shipment mode" in mode["description"]
        assert "Sea freight" in mode["description"]

    async def test_select_without_value_attributes_keeps_options(self):
        props = (await tools_for("contact"))["sendPreAlert"]["parameters"]["properties"]
        assert props["service"]["enum"] == [
            "Sea FCL – Tanjung Priok", "Sea LCL – Tanjung Priok",
            "Pre-arrival document check", "Other"]

    async def test_honeypot_is_not_exposed(self):
        props = (await tools_for("contact"))["sendPreAlert"]["parameters"]["properties"]
        assert "website" not in props

    async def test_field_outside_form_linked_by_form_attribute(self):
        tools = await tools_for("contact")
        late = [t for n, t in tools.items() if "outsideNote" in t["parameters"]["properties"]]
        assert len(late) == 1

    async def test_estimator_fields_and_select_labels(self):
        tools = await tools_for("estimator")
        props = tools["estimateDutyAndTax"]["parameters"]["properties"]
        assert list(props) == ["cif", "currency", "rate", "duty", "pph22"]
        assert props["cif"]["type"] == "number"
        assert props["rate"]["description"] == "Tax exchange rate (rupiah per 1 USD)"
        assert props["pph22"]["enum"][0].startswith("2.5%")


# ---- 2. navigate labels ----------------------------------------------------

class TestNavigateLabels:
    async def test_labels_are_clean(self):
        tools = await tools_for("index")
        pages = tools["navigate"]["parameters"]["properties"]["page"]["enum"]
        # blocks separated by a space, not fused
        assert "Global Gate Customs Registered customs broker · Jakarta" in pages
        # the hidden "short" variant of the CTA is skipped, no stray letters
        assert "Send a pre-alert" in pages
        assert not any("pPre" in p or "Customs" + "Registered" in p for p in pages)
        assert all(len(p) <= 81 for p in pages)
        assert len(pages) == len(set(pages))

    async def test_every_label_has_a_binding(self):
        nav = (await tools_for("index"))["navigate"]
        for label in nav["parameters"]["properties"]["page"]["enum"]:
            assert nav["_link_bindings"][label]


# ---- 3. tool names ---------------------------------------------------------

class TestToolNames:
    @pytest.mark.parametrize("text,expected", [
        ("Duty and tax estimator", "estimateDutyAndTax"),
        ("Send a pre-alert", "sendPreAlert"),
        ("Send this pre-alert", "sendPreAlert"),
        ("Shipment tracker", "trackShipment"),
        ("Contact us", "contactUs"),
    ])
    def test_phrase_to_name(self, text, expected):
        assert _phrase_to_name(text) == expected

    async def test_names_come_from_heading_not_generic_text(self):
        for page, expected in (("estimator", "estimateDutyAndTax"), ("index", "sendPreAlert")):
            names = set(await tools_for(page))
            assert expected in names
            assert "submit" not in names

    def test_generic_submit_text_falls_back_to_form_id(self):
        el = InteractiveElement(kind="form", text="Submit", form_id="newsletter-signup")
        assert _infer_tool_name(el) == "newsletterSignup"

    def test_aria_label_beats_heading(self):
        el = InteractiveElement(kind="form", text="Go", aria_label="Find a branch",
                                heading="Our offices")
        assert _infer_tool_name(el) == "findBranch"

    def test_unique_tool_name_prefers_readable_suffix(self):
        used: set[str] = set()
        assert unique_tool_name("sendPreAlert", used) == "sendPreAlert"
        assert unique_tool_name("sendPreAlert", used, hints=["contact"]) == "sendPreAlertContact"
        assert unique_tool_name("sendPreAlert", used) == "sendPreAlert2"
        assert len(used) == 3

    async def test_names_unique_within_a_page(self):
        ex = await extract_page(url("contact"), stealth=False)
        names = [t["name"] for t in analyze_without_llm(ex)["tools"]]
        assert len(names) == len(set(names))


# ---- executor: groups, selects, result data (local fixture only) -----------

class TestExecutor:
    async def test_estimator_end_to_end(self):
        tools = list((await tools_for("estimator")).values())
        async with WebExecutor(url("estimator"), tools=tools, stealth=False) as ex:
            r = await ex.call("estimateDutyAndTax", {
                "cif": 10000, "currency": "USD", "rate": 16000, "duty": 5,
                "pph22": "2.5%: importer holds an API (most goods)"})
        assert r.success, r.error
        assert r.data["Customs value (CIF in rupiah)"] == "Rp 160,000,000"
        assert r.data["Import duty"] == "Rp 8,000,000"
        assert "data" in r.to_dict()

    async def test_checkbox_group_and_radio_fill_and_unknown_option_rejected(self):
        tools = list((await tools_for("contact")).values())
        async with WebExecutor(url("contact"), tools=tools, stealth=False) as ex:
            bad = await ex.call("sendPreAlert", {"name": "A", "mode": "rail"})
            assert not bad.success and "no option matches" in bad.error
            assert "NOT submitted" in bad.error or "Could not fill" in bad.error
            assert await ex._page.title() != "SUBMITTED"
            ok = await ex.call("sendPreAlert", {
                "name": "A", "email": "a@example.com", "mode": "air",
                "service": "Other", "message": "ten chars or more"})
            assert ok.success, ok.error
            assert await ex._page.title() == "SUBMITTED"   # local fixture handler

        tools = list((await tools_for("index")).values())
        async with WebExecutor(url("index"), tools=tools, stealth=False) as ex:
            sel = tools[0]["parameters"]["properties"]["doc"]["_selector"]
            await ex._fill_field(sel, ["Packing list", "Commercial invoice"], "array")
            checked = await ex._page.eval_on_selector_all(
                sel, "els => els.filter(e => e.checked).map(e => e.value)")
            assert checked == ["Commercial invoice", "Packing list"]
            await ex._fill_field(sel, ["Packing list"], "array")
            checked = await ex._page.eval_on_selector_all(
                sel, "els => els.filter(e => e.checked).map(e => e.value)")
            assert checked == ["Packing list"]


# ---- crawl: names unique across pages (local HTTP server, no internet) -----

class TestCrawlNames:
    async def test_crawl_names_unique_and_forms_complete(self, monkeypatch):
        import functools, http.server, threading
        from webmcp_gen import crawl as crawl_mod
        from webmcp_gen.crawl import crawl_site

        # the crawler upgrades http->https for dedup; the local server is plain http
        monkeypatch.setattr(crawl_mod, "_normalize", lambda u: u.split("#")[0])

        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(FIX))
        handler.log_message = lambda *a, **k: None
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            res = await crawl_site(f"http://127.0.0.1:{srv.server_port}/index.html",
                                   max_pages=4, max_depth=1, stealth=False)
        finally:
            srv.shutdown()
        names = [t["name"] for t in res.tools]
        assert len(names) == len(set(names)), names
        assert {"sendPreAlert", "estimateDutyAndTax", "navigate"} <= set(names)
        assert "submit" not in names
        # the two different "send pre-alert" forms (checklist on / and enquiry on
        # /contact) both survive, one with a readable suffix
        pre = [t for t in res.tools if t["name"].startswith("sendPreAlert")]
        assert len(pre) >= 2
