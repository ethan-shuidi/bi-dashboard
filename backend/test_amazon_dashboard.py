import asyncio
import contextvars
import copy
import json
import os
import time
import unittest
from decimal import Decimal
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from fastapi.testclient import TestClient
import httpx
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
import app as app_module
from app import (
    AMAZON_SALES_ALL_SITES,
    AMAZON_SALES_EUROPE,
    AMAZON_SALES_EUROPE_SITES,
    AMAZON_SALES_ALL_MODEL,
    AMAZON_PRODUCTS,
    AMAZON_STRATEGY_OPTIONS,
    AMAZON_METRIC_SOURCES,
    AMAZON_SERIES,
    AMAZON_SOURCE_FIELDS,
    AMAZON_SALES_TN20_SMALL_SERIES,
    AMAZON_SALES_TARGET_FIELDS,
    ASIN_MAPPING,
    AMAZON_SITE_CODES,
    AMAZON_SITE_ORDER,
    AmazonDataSourceMapping,
    AmazonAdsChartWeeklyHistory,
    AmazonMonthlyTarget,
    AmazonWeeklyTarget,
    Base,
    amazon_empty_row,
    amazon_dashboard_periodic,
    amazon_dashboard_selected_sites,
    amazon_dashboard_sites_or_all,
    amazon_periods,
    amazon_asins_for_product,
    amazon_data_source_default_asins,
    amazon_data_source_mapping,
    amazon_data_source_product_display,
    amazon_data_source_series_display,
    amazon_product,
    product_performance_ad_breakdown,
    product_performance_ad_totals,
    amazon_series,
    amazon_sales_actuals,
    amazon_sales_apply_campaign_ad_cost,
    amazon_sales_campaign_cost_by_series,
    amazon_sales_completion,
    amazon_convert_sales_money_rows,
    amazon_sales_currency,
    amazon_sales_bulk_unit_targets,
    amazon_sales_country_target_payload,
    amazon_sales_derived_targets,
    amazon_sales_europe_target_values,
    amazon_sales_metric_rows,
    amazon_sales_period_change,
    amazon_previous_month_comparison_period,
    amazon_sales_selected_sites,
    amazon_sales_scope,
    amazon_sales_week_time_progress,
    amazon_sales_actual_rows,
    amazon_sales_target_values,
    amazon_sales_target_number,
    amazon_sales_validate_money_reconciliation,
    amazon_usd_exchange_rates,
    amazon_week_label,
    amazon_ads_chart_history_cache_key,
    amazon_ads_chart_rows,
    amazon_ads_charts,
    dashboard_editor,
    dashboard_write_token_valid,
    issue_dashboard_write_token,
    normalize_week_start,
    migrate_amazon_monthly_targets,
    amazon_sid_accounts,
    amazon_strategy_board_groups,
    finalize_strategy_metrics,
    optional_metric,
    strategy_campaign_name,
    require_business_access,
    _lingxing_mcp_result,
    _lingxing_mcp_metadata_cache,
    _amazon_cache,
    _amazon_ads_chart_jobs,
    _amazon_background_fetch,
    _amazon_fx_failure_cache,
    _amazon_inflight_payloads,
    _amazon_ads_chart_job,
    _amazon_sales_dashboard_jobs,
    _amazon_shared_payload,
    _amazon_upstream_priority,
    PriorityAsyncLock,
    _performance_data_quality,
    _record_performance_quality,
    _reset_lingxing_mcp_metadata_cache,
    _lingxing_upstream_priority,
    _lingxing_store_source,
    _lingxing_store_source_message,
    _strategy_campaign_data_quality,
    _strategy_untyped_campaign_diagnostic,
    ad_report_type,
    fetch_mcp_product_performance,
    fetch_product_performance,
    fetch_mcp_campaign_report,
    CampaignReportResult,
    amazon_strategy_board_payload,
    lingxing_mcp_call,
    lingxing_mcp_raw,
    lingxing_mcp_keys,
    lingxing_mcp_shop_rows,
    product_performance_typed_clicks_present,
    validate_strategy_series,
)


def mcp_response(business: dict):
    return httpx.Response(
        200,
        request=httpx.Request("POST", "https://example.test/mcp"),
        json={"result": {"content": [{"type": "text", "text": json.dumps(business)}]}},
    )


def mcp_metadata_responses(tool_id: str, catalog_version: str = "20260915"):
    tool = {
        "toolId": tool_id,
        "schemaVersion": "1.0.1",
        "toolVersionId": 37,
    }
    return [
        mcp_response({"success": True, "data": {"catalogVersion": catalog_version}}),
        mcp_response({"success": True, "data": {"catalogVersion": catalog_version, "tools": [tool]}}),
    ]


def mcp_metadata_responses_without_versions(tool_id: str):
    """Reproduce the 2026-09-17 LingXing catalog response contract."""

    return [
        mcp_response({
            "success": True,
            "data": {
                "usage": "help -> search -> action",
                "total": 1,
                "tools": [{"toolId": tool_id, "displayName": tool_id}],
            },
        }),
        mcp_response({
            "success": True,
            "data": {
                "toolId": tool_id,
                "displayName": tool_id,
                "toolType": "read",
                "inputSchema": {"type": "object", "properties": {}},
            },
        }),
    ]


def reset_mcp_test_state():
    _reset_lingxing_mcp_metadata_cache()
    _amazon_cache.pop(("lingxing-mcp-ad-shops",), None)
    _amazon_cache.pop(("lingxing-stores",), None)
    app_module._lingxing_store_failure_cache.clear()
    app_module._lingxing_openapi_store_failure_cache = None
    app_module._lingxing_mcp_key_states.clear()
    app_module._lingxing_store_source.set(None)


class AmazonDashboardPeriodTests(unittest.TestCase):
    def setUp(self):
        reset_mcp_test_state()
        _amazon_cache.clear()
        _amazon_fx_failure_cache.clear()
        _amazon_ads_chart_jobs.clear()
        _amazon_inflight_payloads.clear()
        _amazon_sales_dashboard_jobs.clear()

    def tearDown(self):
        reset_mcp_test_state()
        _amazon_ads_chart_jobs.clear()
        _amazon_inflight_payloads.clear()
        _amazon_sales_dashboard_jobs.clear()

    def test_dashboard_editor_header_is_decoded_after_safe_transport(self):
        encoded = "%E7%BC%96%E8%BE%91%E8%80%85-abc"
        self.assertEqual(dashboard_editor(encoded), "编辑者-abc")
        self.assertEqual(dashboard_editor("pytest"), "pytest")
        self.assertEqual(dashboard_editor("100%"), "100%")

    def test_priority_lock_lets_foreground_overtake_queued_background_calls(self):
        lock = PriorityAsyncLock()
        order: list[str] = []

        async def acquire(name: str, priority: int, delay: float = 0):
            async with lock.scoped(priority=priority):
                if delay:
                    await asyncio.sleep(delay)
                order.append(name)

        async def scenario():
            foreground_first = asyncio.create_task(acquire("foreground-first", 0, 0.04))
            await asyncio.sleep(0.01)
            background_one = asyncio.create_task(acquire("background-one", 1))
            background_two = asyncio.create_task(acquire("background-two", 1))
            foreground_second = asyncio.create_task(acquire("foreground-second", 0))
            await asyncio.gather(
                foreground_first,
                background_one,
                background_two,
                foreground_second,
            )

        asyncio.run(scenario())
        self.assertEqual(
            order,
            ["foreground-first", "foreground-second", "background-one", "background-two"],
        )

    def test_lingxing_upstream_priority_is_explicit_for_dashboard_sections(self):
        self.assertEqual(_lingxing_upstream_priority(), 0)

        background_token = _amazon_background_fetch.set(True)
        try:
            self.assertEqual(_lingxing_upstream_priority(), 1)
        finally:
            _amazon_background_fetch.reset(background_token)

        chart_token = _amazon_upstream_priority.set(2)
        try:
            self.assertEqual(_lingxing_upstream_priority(), 2)
        finally:
            _amazon_upstream_priority.reset(chart_token)

    def test_ads_chart_job_uses_lowest_lingxing_priority(self):
        periodic = AsyncMock(return_value={"rows": []})
        state: dict[str, object] = {}

        with patch("app.amazon_dashboard_periodic", new=periodic):
            asyncio.run(_amazon_ads_chart_job(
                state,
                date(2026, 9, 7),
                date(2026, 9, 20),
                ["美国"],
                {AMAZON_SERIES[0]},
                {"TN10-主链接-黑色"},
                {"US": {"sid": 1}},
                [],
                "USD",
                {"US": {}},
                False,
                date(2026, 10, 21),
            ))

        self.assertEqual(state["result"], {"rows": []})
        self.assertNotIn("error", state)
        self.assertEqual(periodic.await_args.kwargs["upstream_priority"], 2)

    def test_data_source_initialization_builds_the_complete_site_product_matrix(self):
        database = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        app_module.initialize_amazon_data_source_mappings(database)

        with Session(database) as db:
            rows = list(db.scalars(app_module.select(AmazonDataSourceMapping)))
            self.assertEqual(len(rows), len(AMAZON_SITE_ORDER) * len(AMAZON_PRODUCTS))
            by_key = {(row.site_code, row.product): row for row in rows}
            for site_code, products in ASIN_MAPPING.items():
                for asin, product in products.items():
                    self.assertEqual(by_key[(site_code, product)].asin, asin)
            # The accessory model has no default ASIN: every site gets one
            # empty, editable row whose model and series share the product name.
            for site_name in AMAZON_SITE_ORDER:
                case_row = by_key[(AMAZON_SITE_CODES[site_name], app_module.AMAZON_CASE_PRODUCT)]
                self.assertIsNone(case_row.asin)
                self.assertEqual(case_row.model, app_module.AMAZON_CASE_MODEL)
                self.assertEqual(case_row.series, app_module.AMAZON_CASE_SERIES)

            # A deliberately cleared cloud value must not be restored by a
            # later process restart; only genuinely missing catalog rows seed.
            cleared = by_key[("US", "TN10-主链接-黑色")]
            cleared.asin = None
            db.commit()

        app_module.initialize_amazon_data_source_mappings(database)
        with Session(database) as db:
            self.assertEqual(
                len(list(db.scalars(app_module.select(AmazonDataSourceMapping)))),
                len(AMAZON_SITE_ORDER) * len(AMAZON_PRODUCTS),
            )
            cleared = db.scalar(app_module.select(AmazonDataSourceMapping).where(
                AmazonDataSourceMapping.site_code == "US",
                AmazonDataSourceMapping.product == "TN10-主链接-黑色",
            ))
            self.assertIsNone(cleared.asin)

    def test_dynamic_data_source_mapping_drives_filter_and_product_grouping(self):
        first_product = "TN10-主链接-黑色"
        second_product = "TN10-主链接-银色"
        asin = "B000000001"
        mapping = {"US": {asin: first_product}}
        self.assertEqual(amazon_product("US", asin, mapping), first_product)
        self.assertEqual(amazon_asins_for_product("US", first_product, mapping), [asin])

        captured_filters = []
        original_cache = dict(_amazon_cache)
        _amazon_cache.clear()

        def fetch_with_mapping(next_mapping):
            async def fake_fetch(*args):
                captured_filters.append(args[6])
                return [{"asin": asin, "volume": 1, "net_amount": 10}]

            with patch("app.fetch_product_performance", new=fake_fetch):
                return asyncio.run(amazon_dashboard_periodic(
                    "日", date(2026, 9, 4), date(2026, 9, 4), "美国",
                    set(AMAZON_SERIES), {first_product, second_product},
                    {"US": {"sid": 1}}, asin_mapping=next_mapping,
                ))

        try:
            first = fetch_with_mapping(mapping)
            self.assertEqual(captured_filters[-1], [asin])
            self.assertEqual([row["product"] for row in first["rows"]], [first_product])

            remapped = {site: dict(products) for site, products in mapping.items()}
            remapped["US"][asin] = second_product
            second = fetch_with_mapping(remapped)
            self.assertEqual(captured_filters[-1], [asin])
            self.assertEqual([row["product"] for row in second["rows"]], [second_product])
        finally:
            _amazon_cache.clear()
            _amazon_cache.update(original_cache)

    def test_data_source_endpoint_saves_valid_rows_and_rejects_site_duplicates(self):
        database = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        app_module.initialize_amazon_data_source_mappings(database)
        factory = sessionmaker(bind=database, expire_on_commit=False)

        with patch.object(app_module, "_engine", database), \
             patch.object(app_module, "_session_factory", factory), \
             patch.dict(os.environ, {"SYNC_API_KEY": "test-key"}), \
             TestClient(app_module.app) as client:
            initial = client.get("/api/amazon/data-source/mappings")
            self.assertEqual(initial.status_code, 200)
            body = initial.json()
            self.assertEqual(len(body["rows"]), len(AMAZON_SITE_ORDER) * len(AMAZON_PRODUCTS))
            self.assertTrue(body["data_quality"]["consistent"])

            base_version = body["edit"]["updated_at"]
            saved = client.post("/api/amazon/data-source/mappings", json={
                "items": [{
                    "site_code": "MX",
                    "product": "TN10-主-黑",
                    "asin": "B000000001",
                }],
                "base_updated_at": base_version,
            }, headers={"X-Sync-Key": "test-key", "X-Dashboard-Editor": "pytest"})
            self.assertEqual(saved.status_code, 200)
            saved_body = saved.json()
            self.assertEqual(saved_body["saved"], 1)
            self.assertEqual(
                next(row["asin"] for row in saved_body["rows"] if row["site_code"] == "MX" and row["product"] == "TN10-主-黑"),
                "B000000001",
            )

            next_version = saved_body["edit"]["updated_at"]
            duplicate = client.post("/api/amazon/data-source/mappings", json={
                "items": [
                    {"site_code": "MX", "product": "TN10-主-银", "asin": "B000000001"},
                ],
                "base_updated_at": next_version,
            }, headers={"X-Sync-Key": "test-key", "X-Dashboard-Editor": "pytest"})
            self.assertEqual(duplicate.status_code, 422)
            self.assertIn("同一站点内 ASIN 重复", duplicate.json()["detail"])

            # The same ASIN in another site is intentionally allowed.
            cross_site = client.post("/api/amazon/data-source/mappings", json={
                "items": [
                    {"site_code": "IE", "product": "TN20-主-黑", "asin": "B000000001"},
                ],
                "base_updated_at": next_version,
            }, headers={"X-Sync-Key": "test-key", "X-Dashboard-Editor": "pytest"})
            self.assertEqual(cross_site.status_code, 200)

            invalid = client.post("/api/amazon/data-source/mappings", json={
                "items": [{"site_code": "MX", "product": "TN10-主-橙", "asin": "BAD"}],
                "base_updated_at": cross_site.json()["edit"]["updated_at"],
            }, headers={"X-Sync-Key": "test-key", "X-Dashboard-Editor": "pytest"})
            self.assertEqual(invalid.status_code, 422)
            self.assertIn("ASIN 格式无效", invalid.json()["detail"])

        with Session(database) as db:
            mx = db.scalar(app_module.select(AmazonDataSourceMapping).where(
                AmazonDataSourceMapping.site_code == "MX",
                AmazonDataSourceMapping.product == "TN10-主链接-黑色",
            ))
            ie = db.scalar(app_module.select(AmazonDataSourceMapping).where(
                AmazonDataSourceMapping.site_code == "IE",
                AmazonDataSourceMapping.product == "TN20-主链接-黑色",
            ))
            self.assertEqual(mx.asin, "B000000001")
            self.assertEqual(ie.asin, "B000000001")
            self.assertEqual(mx.updated_by, "pytest")

    def test_data_source_endpoint_supports_asin_swap_within_one_site(self):
        database = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        app_module.initialize_amazon_data_source_mappings(database)
        factory = sessionmaker(bind=database, expire_on_commit=False)

        with patch.object(app_module, "_engine", database), \
             patch.object(app_module, "_session_factory", factory), \
             patch.dict(os.environ, {"SYNC_API_KEY": "test-key"}), \
             TestClient(app_module.app) as client:
            initial = client.get("/api/amazon/data-source/mappings").json()
            by_key = {(row["site_code"], row["product_key"]): row for row in initial["rows"]}
            black = by_key[("US", "TN10-主链接-黑色")]
            silver = by_key[("US", "TN10-主链接-银色")]
            self.assertNotEqual(black["asin"], silver["asin"])

            response = client.post("/api/amazon/data-source/mappings", json={
                "items": [
                    {**black, "asin": silver["asin"]},
                    {**silver, "asin": black["asin"]},
                ],
                "base_updated_at": initial["edit"]["updated_at"],
            }, headers={"X-Sync-Key": "test-key", "X-Dashboard-Editor": "pytest"})
            self.assertEqual(response.status_code, 200)
            result = {(row["site_code"], row["product_key"]): row["asin"] for row in response.json()["rows"]}
            self.assertEqual(result[("US", "TN10-主链接-黑色")], silver["asin"])
            self.assertEqual(result[("US", "TN10-主链接-银色")], black["asin"])

    def test_lingxing_mcp_result_decodes_text_business_payload(self):
        payload = {
            "result": {
                "content": [{
                    "type": "text",
                    "text": json.dumps({"success": True, "data": [{"clicks": 3239}]})
                }]
            }
        }
        self.assertEqual(_lingxing_mcp_result(payload), [{"clicks": 3239}])

    def test_lingxing_rejected_access_token_is_replaced_and_retried(self):
        original_token = dict(app_module._lingxing_token)
        app_module._lingxing_token.clear()
        token_requests = 0

        class TokenClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **_kwargs):
                nonlocal token_requests
                token_requests += 1
                token = "rejected-token" if token_requests == 1 else "replacement-token"
                return httpx.Response(
                    200,
                    request=httpx.Request("POST", "https://example.test/token"),
                    json={"data": {"access_token": token, "expires_in": 3600}},
                )

        try:
            with patch.dict(os.environ, {
                "LINGXING_APP_ID": "test-app-id",
                "LINGXING_APP_SECRET": "test-app-secret",
            }), patch.object(app_module.httpx, "AsyncClient", return_value=TokenClient()):
                first = asyncio.run(app_module.lingxing_access_token())
                second = asyncio.run(app_module.lingxing_access_token(invalid_token=first))

            self.assertEqual(first, "rejected-token")
            self.assertEqual(second, "replacement-token")
        finally:
            app_module._lingxing_token.clear()
            app_module._lingxing_token.update(original_token)

        api_responses = [
            httpx.Response(
                200,
                request=httpx.Request("GET", "https://example.test/stores"),
                json={"code": 400, "msg": "access token not match"},
            ),
            httpx.Response(
                200,
                request=httpx.Request("GET", "https://example.test/stores"),
                json={"code": 200, "data": [{"sid": 101}]},
            ),
        ]
        used_tokens = []

        class ApiClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def get(self, _url, **kwargs):
                used_tokens.append(kwargs["params"]["access_token"])
                return api_responses.pop(0)

        token_mock = AsyncMock(side_effect=["rejected-token", "replacement-token"])
        with patch.object(app_module, "lingxing_access_token", new=token_mock), \
             patch.object(app_module.httpx, "AsyncClient", return_value=ApiClient()):
            body = asyncio.run(app_module.lingxing_get("/stores"))

        self.assertEqual(body, {"code": 200, "data": [{"sid": 101}]})
        self.assertEqual(used_tokens, ["rejected-token", "replacement-token"])
        self.assertEqual(token_mock.await_count, 2)

    def test_amazon_read_endpoints_return_json_when_store_list_fails(self):
        failing_stores = AsyncMock(side_effect=RuntimeError("LingXing API failed: access token not match"))
        environment = {
            "LINGXING_APP_ID": "test-app-id",
            "LINGXING_APP_SECRET": "test-app-secret",
            "LINGXING_MCP_KEY": "test-mcp-key",
            "LINGXING_SIDS_JSON": "{}",
        }
        requests = (
            "/api/amazon/strategy-board?start_date=2026-10-05&end_date=2026-10-11",
            "/api/amazon/ads-charts?start_week=2026-10-05&end_week=2026-10-11&site=%E7%BE%8E%E5%9B%BD&model=TN10",
            "/api/amazon/dashboard?comparison=%E5%91%A8&start_date=2026-10-05&end_date=2026-10-11&site=%E7%BE%8E%E5%9B%BD",
        )
        with patch.dict(os.environ, environment), \
             patch.object(app_module, "lingxing_store_rows", new=failing_stores), \
             patch.object(app_module, "amazon_data_source_mapping_snapshot", new=dict), \
             TestClient(app_module.app, raise_server_exceptions=False) as client:
            for path in requests:
                with self.subTest(path=path):
                    response = client.get(path)
                    self.assertEqual(response.status_code, 502)
                    self.assertEqual(response.headers["content-type"].split(";")[0], "application/json")
                    self.assertIn("access token not match", response.json()["detail"])

    def test_store_catalog_uses_mcp_metadata_only_after_openapi_auth_failure(self):
        openapi_error = RuntimeError("LingXing token request failed: app authentication failed")
        mcp_rows = [{
            "sid": 101,
            "country": "US",
            "alias": "US shop",
            "profile_id": "profile-1",
            "real_status": 1,
        }]
        openapi_mock = AsyncMock(side_effect=openapi_error)
        mcp_mock = AsyncMock(return_value=mcp_rows)

        async def fetch_twice():
            async with app_module._lingxing_store_lock:
                app_module._lingxing_store_source.set(None)
            first = await app_module.lingxing_store_rows()
            source_after_first = _lingxing_store_source_message()
            second = await app_module.lingxing_store_rows()
            return first, source_after_first, second

        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-mcp-key"}), \
             patch.object(app_module, "_lingxing_openapi_store_rows", new=openapi_mock), \
             patch.object(app_module, "lingxing_mcp_shop_rows", new=mcp_mock):
            first, source_after_first, second = asyncio.run(fetch_twice())

        self.assertEqual(openapi_mock.await_count, 1)
        self.assertEqual(mcp_mock.await_count, 1)
        self.assertEqual(first, second)
        self.assertEqual(first[0]["country"], "美国")
        self.assertEqual(first[0]["has_ads_setting"], 1)
        self.assertEqual(first[0]["_store_source"], "mcp")
        self.assertEqual(source_after_first["store_catalog_source"], "mcp_fallback")
        self.assertIn("业务数据口径不变", source_after_first["store_catalog_notice"])

    def test_cached_openapi_store_rate_limit_still_falls_back_to_mcp_metadata(self):
        app_module._lingxing_openapi_store_failure_cache = (
            time.monotonic(),
            "LingXing API failed: 操作过于频繁",
            True,
        )
        mcp_rows = [{"sid": 101, "country": "US", "profile_id": "profile-1"}]

        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-mcp-key"}), \
             patch.object(app_module, "lingxing_mcp_shop_rows", new=AsyncMock(return_value=mcp_rows)):

            async def fetch_with_source():
                rows = await app_module.lingxing_store_rows()
                return rows, _lingxing_store_source_message()

            rows, source = asyncio.run(fetch_with_source())

        self.assertEqual(rows[0]["_store_source"], "mcp")
        self.assertEqual(source["store_catalog_source"], "mcp_fallback")
        self.assertIsNone(app_module._lingxing_store_failure_snapshot())

    def test_cached_openapi_store_error_does_not_wrap_its_summary_repeatedly(self):
        original_summary = "LingXing API failed: invalid business response"
        app_module._lingxing_openapi_store_failure_cache = (
            time.monotonic(),
            original_summary,
            False,
        )

        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, original_summary):
                asyncio.run(app_module.lingxing_store_rows())
            first_summary = app_module._lingxing_openapi_store_failure_snapshot()["summary"]
            app_module._lingxing_store_failure_cache.clear()
            with self.assertRaisesRegex(RuntimeError, original_summary):
                asyncio.run(app_module.lingxing_store_rows())
            second_summary = app_module._lingxing_openapi_store_failure_snapshot()["summary"]

        self.assertEqual(first_summary, original_summary)
        self.assertEqual(second_summary, original_summary)

    def test_transient_mcp_store_failure_uses_short_negative_cache(self):
        openapi_error = RuntimeError("LingXing token request failed: app authentication failed")
        mcp_error = RuntimeError("LingXing MCP request failed: 内部错误")
        openapi_mock = AsyncMock(side_effect=openapi_error)
        mcp_mock = AsyncMock(side_effect=mcp_error)

        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-mcp-key"}), \
             patch.object(app_module, "_lingxing_openapi_store_rows", new=openapi_mock), \
             patch.object(app_module, "lingxing_mcp_shop_rows", new=mcp_mock):
            with self.assertRaisesRegex(RuntimeError, "内部错误"):
                asyncio.run(app_module.lingxing_store_rows())

            snapshot = app_module._lingxing_store_failure_snapshot()
            self.assertIsNotNone(snapshot)
            self.assertLessEqual(snapshot["retry_in_seconds"], 3.0)

            # A transient upstream failure must not inherit the 30-second
            # terminal-failure cache.  Backdate only its actual short TTL and
            # verify the next request retries both LingXing paths.
            stored_at, summary, ttl = app_module._lingxing_store_failure_cache["stores"]
            app_module._lingxing_store_failure_cache["stores"] = (
                stored_at - ttl - 0.01,
                summary,
                ttl,
            )
            with self.assertRaisesRegex(RuntimeError, "内部错误"):
                asyncio.run(app_module.lingxing_store_rows())

        self.assertEqual(openapi_mock.await_count, 2)
        self.assertEqual(mcp_mock.await_count, 2)

    def test_store_catalog_failure_does_not_fallback_on_business_errors(self):
        openapi_error = RuntimeError("LingXing token request failed: invalid business response")
        mcp_mock = AsyncMock(return_value=[{"sid": 101, "country": "US"}])

        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-mcp-key"}), \
             patch.object(app_module, "_lingxing_openapi_store_rows", new=AsyncMock(side_effect=openapi_error)), \
             patch.object(app_module, "lingxing_mcp_shop_rows", new=mcp_mock):
            with self.assertRaisesRegex(RuntimeError, "invalid business response"):
                asyncio.run(app_module.lingxing_store_rows())
        mcp_mock.assert_not_awaited()

    def test_store_catalog_failure_is_negatively_cached(self):
        openapi_error = RuntimeError("LingXing API failed: invalid business response")
        openapi_mock = AsyncMock(side_effect=openapi_error)
        mcp_mock = AsyncMock(return_value=[{"sid": 101, "country": "US"}])
        environment = {"LINGXING_MCP_KEY": "test-mcp-key"}

        with patch.dict(os.environ, environment), \
             patch.object(app_module, "_lingxing_openapi_store_rows", new=openapi_mock), \
             patch.object(app_module, "lingxing_mcp_shop_rows", new=mcp_mock):
            with self.assertRaisesRegex(RuntimeError, "invalid business response"):
                asyncio.run(app_module.lingxing_store_rows())
            with self.assertRaisesRegex(RuntimeError, "failed recently"):
                asyncio.run(app_module.lingxing_store_rows())

        self.assertEqual(openapi_mock.await_count, 1)
        self.assertEqual(mcp_mock.await_count, 0)
        self.assertIsNotNone(app_module._lingxing_store_failure_snapshot())

    def test_status_exposes_key_pool_without_key_material(self):
        environment = {
            "LINGXING_MCP_KEY": "primary-secret-value",
            "LINGXING_MCP_KEY2": "secondary-secret-value",
        }
        with patch.dict(os.environ, environment):
            result = app_module.status()

        pool = result["amazon_mcp_pool"]
        self.assertEqual(pool["configured_channels"], 2)
        self.assertEqual(len({item["key_digest"] for item in pool["channels"]}), 2)
        self.assertTrue(all(len(item["key_digest"]) == 8 for item in pool["channels"]))
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("primary-secret-value", serialized)
        self.assertNotIn("secondary-secret-value", serialized)

    def test_mcp_key_pool_separates_mcp_and_openapi_key_names(self):
        environment = {
            "LINGXING_MCP_KEY": "primary-secret-value",
            "LINGXING_MCP_KEY2": "secondary-secret-value",
            "LINGXING_MCP_KEY3": "tertiary-secret-value",
            "LINGXING_API_KEY2": "openapi-secondary-secret-value",
            "LINGXING_API_KEY3": "openapi-tertiary-secret-value",
            "LINGXING_API_KEY4": "openapi-quaternary-secret-value",
        }
        with patch.dict(os.environ, environment):
            result = app_module.status()

        # MCP-named keys plus the generic API_KEY2/3 compatibility channels;
        # API_KEY4 is not a compatibility name and stays out of the pool.
        self.assertEqual(result["amazon_mcp_pool"]["configured_channels"], 5)
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("primary-secret-value", serialized)
        self.assertNotIn("secondary-secret-value", serialized)
        self.assertNotIn("tertiary-secret-value", serialized)
        self.assertNotIn("openapi-secondary-secret-value", serialized)
        self.assertNotIn("openapi-tertiary-secret-value", serialized)
        self.assertNotIn("openapi-quaternary-secret-value", serialized)

    def test_store_endpoint_classifies_rate_limit_and_openapi_authorization_failure(self):
        rate_limit = RuntimeError("LingXing MCP request failed: 认证请求过于频繁，请稍后重试")
        auth_failure = RuntimeError("LingXing token request failed: app authentication failed")
        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-mcp-key"}), \
             patch("app.lingxing_store_rows", new=AsyncMock(side_effect=[rate_limit, auth_failure])), \
             TestClient(app_module.app, raise_server_exceptions=False) as client:
            limited = client.get("/api/amazon/stores")
            unauthorized = client.get("/api/amazon/stores")

        self.assertEqual(limited.status_code, 429)
        self.assertIn("领星店铺列表接口限流", limited.json()["detail"])
        self.assertEqual(unauthorized.status_code, 502)
        self.assertIn("领星 OpenAPI 店铺授权失败", unauthorized.json()["detail"])

    def test_dashboard_refresh_forces_periodic_fetch_without_clearing_unrelated_cache(self):
        protected = (time.monotonic(), {"value": 1})
        protected_storage_key = ("amazon-product-dashboard", ("protected-namespace",))
        dict.__setitem__(_amazon_cache, protected_storage_key, protected)
        periodic = AsyncMock(return_value={"rows": [], "data_quality": {}})
        environment = {
            "LINGXING_MCP_KEY": "test-mcp-key",
            "LINGXING_SIDS_JSON": json.dumps({"美国": {"sid": 101}}, ensure_ascii=False),
        }
        with patch.dict(os.environ, environment), \
             patch("app.amazon_data_source_mapping_snapshot", new=dict), \
             patch("app.amazon_dashboard_periodic", new=periodic), TestClient(
                 app_module.app, raise_server_exceptions=False,
             ) as client:
            response = client.get(
                "/api/amazon/dashboard"
                "?comparison=%E5%91%A8&start_date=2026-10-05&end_date=2026-10-11"
                "&site=%E7%BE%8E%E5%9B%BD&refresh=true"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"rows": [], "data_quality": {}})
        self.assertTrue(periodic.call_args.kwargs["force_refresh"])
        self.assertIn(protected_storage_key, _amazon_cache)
        self.assertEqual(dict.__getitem__(_amazon_cache, protected_storage_key), protected)

    def test_lingxing_mcp_key_pool_includes_four_independent_keys(self):
        environment = {
            "LINGXING_MCP_KEY": "key-one",
            "LINGXING_MCP_KEY2": "key-two",
            "LINGXING_MCP_KEY3": "key-three",
            "LINGXING_MCP_KEY4": "key-four",
        }
        with patch.dict(os.environ, environment):
            self.assertEqual(lingxing_mcp_keys(), [
                "key-one", "key-two", "key-three", "key-four",
            ])

    def test_mcp_product_performance_preserves_ad_type_clicks(self):
        action_response = mcp_response({
            "success": True,
            "data": {"list": [{
                "asin": "B0TEST",
                "clicks": 4226,
                "ad_impressions_sp": 100,
                "shared_ad_impressions_sb": 20,
                "shared_ad_impressions_sbv": 10,
                "ad_impressions_sd": 5,
                "ad_clicks_sp": 3239,
                "ad_clicks_sb": 417,
                "ad_clicks_sbv": 100,
                "ad_clicks_sd": 470,
                "ads_sp_sales_volume_quantity": 30,
                "shared_ads_sb_sales_volume_quantity": 4,
                "shared_ads_sbv_sales_volume_quantity": 1,
                "ads_sd_sales_volume_quantity": 2,
                "ad_order_quantity_sp": 29,
                "shared_ad_order_quantity_sb": 4,
                "shared_ad_order_quantity_sbv": 1,
                "ad_order_quantity_sd": 2,
            }]},
        })
        client = AsyncMock()
        client.post.side_effect = [action_response]
        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-key"}):
            reset_mcp_test_state()
            rows = asyncio.run(fetch_mcp_product_performance(14292, date(2026, 9, 7), date(2026, 9, 13), client))
            reset_mcp_test_state()
        self.assertEqual(product_performance_ad_breakdown(rows[0])["sp"]["clicks"], 3239)
        self.assertEqual(product_performance_ad_breakdown(rows[0])["sb"]["clicks"], 417)
        self.assertEqual(product_performance_ad_breakdown(rows[0])["sbv"]["clicks"], 100)
        self.assertEqual(product_performance_ad_breakdown(rows[0])["sd"]["clicks"], 470)
        self.assertTrue(product_performance_typed_clicks_present(rows[0]))
        self.assertEqual(client.post.call_count, 1)

    def test_mcp_product_performance_explicitly_requests_currency(self):
        captured: list[dict] = []

        async def fake_call(tool_id, params, client):
            captured.append(params)
            return {"list": []}

        with patch("app.lingxing_mcp_call", new=fake_call):
            rows = asyncio.run(fetch_mcp_product_performance(
                101, date(2026, 9, 4), date(2026, 9, 4),
                AsyncMock(), None, "USD",
            ))

        self.assertEqual(rows, [])
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["currency_code"], "USD")
        self.assertEqual(captured[0]["offset"], 0)
        self.assertEqual(captured[0]["length"], 500)

    def test_mcp_product_performance_paginates_current_schema_page_limit(self):
        captured: list[dict] = []

        async def fake_call(tool_id, params, client):
            self.assertEqual(tool_id, "query_product_performance_asin_lists")
            captured.append(params)
            page = params["offset"] // params["length"]
            row_count = params["length"] if page == 0 else 1
            return {
                "total": 501,
                "list": [{"asin": f"B0TEST-{index}", "page": page} for index in range(row_count)],
            }

        with patch("app.lingxing_mcp_call", new=fake_call):
            rows = asyncio.run(fetch_mcp_product_performance(
                101, date(2026, 9, 4), date(2026, 9, 10), AsyncMock(),
            ))

        self.assertEqual(len(rows), 501)
        self.assertEqual([item["offset"] for item in captured], [0, 500])
        self.assertTrue(all(item["length"] == 500 for item in captured))
        self.assertEqual(rows[0]["page"], 0)
        self.assertEqual(rows[-1]["page"], 1)

    def test_mcp_campaign_report_resolves_profile_and_keeps_real_name(self):
        shops_response = mcp_response({
            "success": True,
            "data": [{"sid": 14292, "profile_id": "2815938091388375"}],
        })
        campaign_response = mcp_response({
            "success": True,
            "data": {
                "recordsFiltered": 1,
                "data": [{"campaign_id": "123", "name": "真实活动名称", "ads_type": "SP"}],
            },
        })
        client = AsyncMock()
        client.post.side_effect = [
            shops_response,
            campaign_response,
        ]
        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-key"}):
            reset_mcp_test_state()
            result = asyncio.run(fetch_mcp_campaign_report(14292, date(2026, 9, 7), date(2026, 9, 13), client))
            reset_mcp_test_state()
        self.assertEqual(result.rows[0]["name"], "真实活动名称")
        self.assertEqual(result.rows[0]["campaign_id"], "123")
        self.assertEqual(result.expected, 1)
        self.assertEqual(result.pages, 1)
        self.assertTrue(result.complete)
        self.assertEqual(client.post.call_count, 2)

    def test_mcp_catalog_update_error_is_not_retried_with_legacy_arguments(self):
        error_response = mcp_response({
            "success": False,
            "code": 102,
            "msg": "工具参数定义已更新，请刷新工具列表后重新调用。",
        })
        client = AsyncMock()
        client.post.side_effect = [
            error_response,
        ]
        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-key"}):
            reset_mcp_test_state()
            with self.assertRaisesRegex(RuntimeError, "工具参数定义已更新"):
                asyncio.run(lingxing_mcp_call("ad_campaign_report", {"page": 1}, client))
            reset_mcp_test_state()
        self.assertEqual(client.post.call_count, 1)
        action_arguments = client.post.call_args_list[-1].kwargs["json"]["params"]["arguments"]
        self.assertEqual(action_arguments, {"toolId": "ad_campaign_report", "params": {"page": 1}})

    def test_mcp_known_metadata_avoids_discovery_requests(self):
        action_response = mcp_response({"success": True, "data": {"value": 42}})
        client = AsyncMock()
        client.post.side_effect = [
            action_response,
        ]
        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-key"}):
            reset_mcp_test_state()
            result = asyncio.run(lingxing_mcp_call("ad_auth_shops", {}, client))
            reset_mcp_test_state()
        self.assertEqual(result, {"value": 42})
        self.assertEqual(client.post.call_count, 1)
        action_arguments = client.post.call_args_list[-1].kwargs["json"]["params"]["arguments"]
        self.assertEqual(action_arguments, {"toolId": "ad_auth_shops", "params": {}})

    def test_mcp_rate_limit_retries_then_enters_cooldown(self):
        rate_limited = mcp_response({"success": False, "msg": "认证请求过于频繁，请稍后重试"})
        client = AsyncMock()
        client.post.side_effect = [rate_limited, rate_limited]
        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-key", "LINGXING_MCP_KEY2": ""}), \
             patch.object(app_module, "LINGXING_MCP_MIN_REQUEST_INTERVAL_SECONDS", 0.0), \
             patch.object(app_module, "LINGXING_MCP_RATE_LIMIT_RETRY_DELAYS_SECONDS", (0.0,)), \
             patch.object(app_module, "LINGXING_MCP_RATE_LIMIT_COOLDOWN_SECONDS", 20.0):
            with self.assertRaisesRegex(RuntimeError, "认证请求过于频繁"):
                asyncio.run(lingxing_mcp_raw("action", {}, client))
            self.assertEqual(len(app_module._lingxing_mcp_key_states), 1)
            self.assertGreater(
                next(iter(app_module._lingxing_mcp_key_states.values()))["cooldown_until"],
                time.monotonic(),
            )
            with self.assertRaisesRegex(RuntimeError, "冷却中"):
                asyncio.run(lingxing_mcp_raw("action", {}, client))
        self.assertEqual(client.post.call_count, 2)

    def test_mcp_transport_timeout_falls_back_to_next_key(self):
        success = mcp_response({"success": True, "data": {"value": 42}})
        client = AsyncMock()
        client.post.side_effect = [httpx.ReadTimeout("upstream read timeout"), success]
        with patch.dict(os.environ, {
            "LINGXING_MCP_KEY": "primary-test-key",
            "LINGXING_MCP_KEY2": "secondary-test-key",
        }), patch.object(app_module, "LINGXING_MCP_MIN_REQUEST_INTERVAL_SECONDS", 0.0), \
             patch.object(app_module, "LINGXING_MCP_REQUEST_TIMEOUT_SECONDS", 81.5):
            try:
                self.assertEqual(asyncio.run(lingxing_mcp_raw("action", {}, client)), {"value": 42})
            finally:
                reset_mcp_test_state()

        self.assertEqual(client.post.call_count, 2)
        used_keys = [call.kwargs["headers"]["X-Mcp-Key"] for call in client.post.call_args_list]
        self.assertEqual(used_keys, ["primary-test-key", "secondary-test-key"])
        self.assertEqual(client.post.call_args.kwargs["timeout"], 81.5)

    def test_mcp_invalid_key_falls_back_and_enters_cooldown(self):
        invalid_key = mcp_response({
            "success": False,
            "msg": "MCP Key无效或已失效，请检查x-mcp-key配置",
        })
        success = mcp_response({"success": True, "data": {"value": 42}})
        client = AsyncMock()
        client.post.side_effect = [invalid_key, success, success]
        with patch.dict(os.environ, {
            "LINGXING_MCP_KEY": "primary-test-key",
            "LINGXING_MCP_KEY2": "secondary-test-key",
        }), patch.object(app_module, "LINGXING_MCP_MIN_REQUEST_INTERVAL_SECONDS", 0.0):
            try:
                self.assertEqual(asyncio.run(lingxing_mcp_raw("action", {}, client)), {"value": 42})
                primary_digest = app_module._lingxing_mcp_state_key("primary-test-key")
                primary_state = app_module._lingxing_mcp_key_states[primary_digest]
                self.assertGreater(primary_state["invalid_until"], time.monotonic())
                self.assertEqual(asyncio.run(lingxing_mcp_raw("action", {}, client)), {"value": 42})
            finally:
                reset_mcp_test_state()

        self.assertEqual(client.post.call_count, 3)
        used_keys = [call.kwargs["headers"]["X-Mcp-Key"] for call in client.post.call_args_list]
        self.assertEqual(used_keys, ["primary-test-key", "secondary-test-key", "secondary-test-key"])

    def test_mcp_invalid_key_after_all_channels_raises_original_error(self):
        invalid_key = mcp_response({
            "success": False,
            "msg": "MCP Key无效或已失效，请检查x-mcp-key配置",
        })
        client = AsyncMock()
        client.post.side_effect = [invalid_key, invalid_key]
        with patch.dict(os.environ, {
            "LINGXING_MCP_KEY": "primary-test-key",
            "LINGXING_MCP_KEY2": "secondary-test-key",
        }), patch.object(app_module, "LINGXING_MCP_MIN_REQUEST_INTERVAL_SECONDS", 0.0):
            try:
                with self.assertRaisesRegex(RuntimeError, "MCP Key无效或已失效") as caught:
                    asyncio.run(lingxing_mcp_raw("action", {}, client))
                self.assertNotIn("认证请求过于频繁", str(caught.exception))
            finally:
                reset_mcp_test_state()

        self.assertEqual(client.post.call_count, 2)

    def test_mcp_server_error_falls_back_to_next_key(self):
        server_error = httpx.Response(
            503,
            request=httpx.Request("POST", "https://example.test/mcp"),
        )
        success = mcp_response({"success": True, "data": {"value": 42}})
        client = AsyncMock()
        client.post.side_effect = [server_error, success]
        with patch.dict(os.environ, {
            "LINGXING_MCP_KEY": "primary-test-key",
            "LINGXING_MCP_KEY2": "secondary-test-key",
        }), patch.object(app_module, "LINGXING_MCP_MIN_REQUEST_INTERVAL_SECONDS", 0.0):
            try:
                self.assertEqual(asyncio.run(lingxing_mcp_raw("action", {}, client)), {"value": 42})
            finally:
                reset_mcp_test_state()

        used_keys = [call.kwargs["headers"]["X-Mcp-Key"] for call in client.post.call_args_list]
        self.assertEqual(used_keys, ["primary-test-key", "secondary-test-key"])

    def test_mcp_internal_business_error_falls_back_to_next_key(self):
        internal_error = mcp_response({"success": False, "msg": "内部错误"})
        success = mcp_response({"success": True, "data": {"value": 42}})
        client = AsyncMock()
        client.post.side_effect = [internal_error, success]
        with patch.dict(os.environ, {
            "LINGXING_MCP_KEY": "primary-test-key",
            "LINGXING_MCP_KEY2": "secondary-test-key",
        }), patch.object(app_module, "LINGXING_MCP_MIN_REQUEST_INTERVAL_SECONDS", 0.0):
            try:
                self.assertEqual(asyncio.run(lingxing_mcp_raw("action", {}, client)), {"value": 42})
                states = list(app_module._lingxing_mcp_key_states.values())
                self.assertEqual(states[0]["last_error_kind"], "server_error")
                self.assertEqual(states[0]["cooldown_until"], 0.0)
                self.assertEqual(states[0]["invalid_until"], 0.0)
            finally:
                reset_mcp_test_state()

        used_keys = [call.kwargs["headers"]["X-Mcp-Key"] for call in client.post.call_args_list]
        self.assertEqual(used_keys, ["primary-test-key", "secondary-test-key"])

    def test_mcp_internal_business_error_tries_every_key_before_failing(self):
        internal_error = mcp_response({"success": False, "msg": "内部错误"})
        client = AsyncMock()
        client.post.side_effect = [internal_error] * 3
        with patch.dict(os.environ, {
            "LINGXING_MCP_KEY": "primary-test-key",
            "LINGXING_MCP_KEY2": "secondary-test-key",
            "LINGXING_MCP_KEY3": "tertiary-test-key",
        }), patch.object(app_module, "LINGXING_MCP_MIN_REQUEST_INTERVAL_SECONDS", 0.0):
            try:
                with self.assertRaisesRegex(
                    RuntimeError,
                    r"LingXing MCP transient server error after 3 channel\(s\)",
                ) as caught:
                    asyncio.run(lingxing_mcp_raw("action", {}, client))
                self.assertNotIn("primary-test-key", str(caught.exception))
                self.assertNotIn("secondary-test-key", str(caught.exception))
                self.assertNotIn("tertiary-test-key", str(caught.exception))
            finally:
                reset_mcp_test_state()

        self.assertEqual(client.post.call_count, 3)

    def test_mcp_unknown_business_error_does_not_fall_blindly_to_next_key(self):
        business_error = mcp_response({"success": False, "msg": "invalid business response"})
        success = mcp_response({"success": True, "data": {"value": 42}})
        client = AsyncMock()
        client.post.side_effect = [business_error, success]
        with patch.dict(os.environ, {
            "LINGXING_MCP_KEY": "primary-test-key",
            "LINGXING_MCP_KEY2": "secondary-test-key",
        }), patch.object(app_module, "LINGXING_MCP_MIN_REQUEST_INTERVAL_SECONDS", 0.0):
            try:
                with self.assertRaisesRegex(RuntimeError, "invalid business response"):
                    asyncio.run(lingxing_mcp_raw("action", {}, client))
            finally:
                reset_mcp_test_state()

        self.assertEqual(client.post.call_count, 1)
        used_keys = [call.kwargs["headers"]["X-Mcp-Key"] for call in client.post.call_args_list]
        self.assertEqual(used_keys, ["primary-test-key"])

    def test_mcp_transport_error_after_all_channels_has_safe_summary(self):
        client = AsyncMock()
        client.post.side_effect = [httpx.ReadTimeout("upstream read timeout")] * 3
        with patch.dict(os.environ, {
            "LINGXING_MCP_KEY": "primary-test-key",
            "LINGXING_MCP_KEY2": "secondary-test-key",
            "LINGXING_MCP_KEY3": "tertiary-test-key",
        }), patch.object(app_module, "LINGXING_MCP_MIN_REQUEST_INTERVAL_SECONDS", 0.0):
            try:
                with self.assertRaisesRegex(
                    RuntimeError,
                    r"LingXing MCP transport error after 3 channel\(s\): ReadTimeout",
                ) as caught:
                    asyncio.run(lingxing_mcp_raw("action", {}, client))
                self.assertNotIn("primary-test-key", str(caught.exception))
                self.assertNotIn("secondary-test-key", str(caught.exception))
                self.assertNotIn("tertiary-test-key", str(caught.exception))
            finally:
                reset_mcp_test_state()

        self.assertEqual(client.post.call_count, 3)

    def test_mcp_secondary_key_takes_over_when_primary_is_rate_limited(self):
        rate_limited = mcp_response({"success": False, "msg": "认证请求过于频繁，请稍后重试"})
        success = mcp_response({"success": True, "data": {"value": 42}})
        client = AsyncMock()
        client.post.side_effect = [rate_limited, success, success]
        with patch.dict(os.environ, {
            "LINGXING_MCP_KEY": "primary-test-key",
            "LINGXING_MCP_KEY2": "secondary-test-key",
        }), patch.object(app_module, "LINGXING_MCP_MIN_REQUEST_INTERVAL_SECONDS", 0.0), \
             patch.object(app_module, "LINGXING_MCP_RATE_LIMIT_COOLDOWN_SECONDS", 20.0):
            try:
                self.assertEqual(asyncio.run(lingxing_mcp_raw("action", {}, client)), {"value": 42})
                self.assertEqual(asyncio.run(lingxing_mcp_raw("action", {}, client)), {"value": 42})
            finally:
                reset_mcp_test_state()
        used_keys = [call.kwargs["headers"]["X-Mcp-Key"] for call in client.post.call_args_list]
        self.assertEqual(used_keys, ["primary-test-key", "secondary-test-key", "secondary-test-key"])

    def test_mcp_three_key_pool_rotates_and_third_key_takes_over(self):
        rate_limited = mcp_response({"success": False, "msg": "认证请求过于频繁，请稍后重试"})
        success = mcp_response({"success": True, "data": {"value": 42}})
        client = AsyncMock()
        client.post.side_effect = [
            rate_limited,
            rate_limited,
            success,
            success,
        ]
        environment = {
            "LINGXING_MCP_KEY": "primary-test-key",
            "LINGXING_MCP_KEY2": "secondary-test-key",
            "LINGXING_MCP_KEY3": "tertiary-test-key",
        }
        with patch.dict(os.environ, environment), \
             patch.object(app_module, "LINGXING_MCP_MIN_REQUEST_INTERVAL_SECONDS", 0.0), \
             patch.object(app_module, "LINGXING_MCP_RATE_LIMIT_COOLDOWN_SECONDS", 20.0):
            try:
                self.assertEqual(asyncio.run(lingxing_mcp_raw("action", {}, client)), {"value": 42})
                self.assertEqual(asyncio.run(lingxing_mcp_raw("action", {}, client)), {"value": 42})
            finally:
                reset_mcp_test_state()
        used_keys = [call.kwargs["headers"]["X-Mcp-Key"] for call in client.post.call_args_list]
        self.assertEqual(
            used_keys,
            ["primary-test-key", "secondary-test-key", "tertiary-test-key", "tertiary-test-key"],
        )

    def test_mcp_three_key_pool_uses_three_channels_concurrently(self):
        async def scenario():
            success = mcp_response({"success": True, "data": {"value": 42}})
            entered = 0
            all_entered = asyncio.Event()
            used_keys: list[str] = []

            class BarrierClient:
                async def post(self, _url, **kwargs):
                    nonlocal entered
                    entered += 1
                    used_keys.append(kwargs["headers"]["X-Mcp-Key"])
                    if entered < 3:
                        await all_entered.wait()
                    else:
                        all_entered.set()
                    return success

            results = await asyncio.gather(*[
                lingxing_mcp_raw("action", {"request": index}, BarrierClient())
                for index in range(3)
            ])
            return results, used_keys

        environment = {
            "LINGXING_MCP_KEY": "primary-test-key",
            "LINGXING_MCP_KEY2": "secondary-test-key",
            "LINGXING_MCP_KEY3": "tertiary-test-key",
        }
        with patch.dict(os.environ, environment), \
             patch.object(app_module, "LINGXING_MCP_MIN_REQUEST_INTERVAL_SECONDS", 0.0):
            try:
                results, used_keys = asyncio.run(scenario())
            finally:
                reset_mcp_test_state()

        self.assertEqual(results, [{"value": 42}] * 3)
        self.assertEqual(set(used_keys), {"primary-test-key", "secondary-test-key", "tertiary-test-key"})

    def test_concurrent_boards_only_use_their_own_key_lane(self):
        async def scenario():
            success = mcp_response({"success": True, "data": {"value": 42}})
            used_keys: dict[str, list[str]] = {"summary": [], "strategy": []}

            class RecordingClient:
                async def post(self, _url, **kwargs):
                    lane = app_module._lingxing_dashboard_lane.get()
                    used_keys.setdefault(lane, []).append(kwargs["headers"]["X-Mcp-Key"])
                    await asyncio.sleep(0)
                    return success

            async def board(lane, requests):
                with app_module.lingxing_dashboard_lane(lane):
                    await asyncio.gather(*[
                        lingxing_mcp_raw("action", {"lane": lane, "index": index}, RecordingClient())
                        for index in range(requests)
                    ])

            # Both boards are loading at the same time, as on page open.
            await asyncio.gather(board("summary", 4), board("strategy", 4))
            return used_keys

        environment = {
            "LINGXING_MCP_KEY": "primary-test-key",
            "LINGXING_MCP_KEY2": "secondary-test-key",
            "LINGXING_MCP_KEY3": "tertiary-test-key",
        }
        with patch.dict(os.environ, environment), \
             patch.object(app_module, "LINGXING_MCP_MIN_REQUEST_INTERVAL_SECONDS", 0.0):
            try:
                used_keys = asyncio.run(scenario())
            finally:
                reset_mcp_test_state()

        # The summary board never touches the strategy key while the strategy
        # board is still loading, and the strategy board never touches the
        # summary keys. Within a lane the first free key serves the request.
        self.assertTrue(set(used_keys["summary"]) <= {"primary-test-key", "secondary-test-key"})
        self.assertEqual(set(used_keys["strategy"]), {"tertiary-test-key"})
        self.assertEqual(len(used_keys["summary"]), 4)
        self.assertEqual(len(used_keys["strategy"]), 4)

    def test_mcp_lock_lets_foreground_dashboard_overtake_background_chart_calls(self):
        success = mcp_response({"success": True, "data": {"value": 42}})
        order: list[str] = []
        current_request_name = contextvars.ContextVar("current_request_name")

        class Client:
            async def post(self, _url, **kwargs):
                await asyncio.sleep(0)
                order.append(current_request_name.get())
                return success

        async def request(name: str, *, background: bool):
            name_token = current_request_name.set(name)
            token = app_module._amazon_background_fetch.set(background)
            try:
                await lingxing_mcp_raw("action", {}, Client())
            finally:
                app_module._amazon_background_fetch.reset(token)
                current_request_name.reset(name_token)
            return name

        async def scenario():
            # Two background calls execute/queue first. The foreground board
            # request must overtake any background call that is still queued.
            tasks = [
                asyncio.create_task(request("background-1", background=True)),
                asyncio.create_task(request("background-2", background=True)),
                asyncio.create_task(request("background-3", background=True)),
            ]
            await asyncio.sleep(0)
            tasks.append(asyncio.create_task(request("foreground", background=False)))
            await asyncio.sleep(0)
            return await asyncio.gather(*tasks)

        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-key"}), \
                patch.object(app_module, "LINGXING_MCP_MIN_REQUEST_INTERVAL_SECONDS", 0.0):
            try:
                names = asyncio.run(scenario())
            finally:
                reset_mcp_test_state()

        self.assertEqual(names, ["background-1", "background-2", "background-3", "foreground"])
        self.assertEqual(order, ["background-1", "background-2", "foreground", "background-3"])

    def test_identical_inflight_payloads_share_one_fetch_and_return_private_copies(self):
        async def scenario():
            started = asyncio.Event()
            release = asyncio.Event()
            calls = 0

            async def factory():
                nonlocal calls
                calls += 1
                started.set()
                await release.wait()
                return {"rows": [{"value": 1}]}

            first = asyncio.create_task(_amazon_shared_payload(("shared",), factory))
            await started.wait()
            second = asyncio.create_task(_amazon_shared_payload(("shared",), factory))
            release.set()
            first, second = await asyncio.gather(first, second)
            return first, second, calls

        first, second, calls = asyncio.run(scenario())
        self.assertEqual(calls, 1)
        self.assertEqual(first, second)
        self.assertIsNot(first, second)
        first["rows"][0]["value"] = 999
        self.assertEqual(second["rows"][0]["value"], 1)
        self.assertFalse(_amazon_inflight_payloads)

    def test_identical_inflight_payload_error_reaches_every_waiter(self):
        async def scenario():
            started = asyncio.Event()
            release = asyncio.Event()
            calls = 0

            async def factory():
                nonlocal calls
                calls += 1
                started.set()
                await release.wait()
                raise RuntimeError("upstream unavailable")

            first = asyncio.create_task(_amazon_shared_payload(("error",), factory))
            await started.wait()
            second = asyncio.create_task(_amazon_shared_payload(("error",), factory))
            release.set()
            first, second = await asyncio.gather(first, second, return_exceptions=True)
            return first, second, calls

        first, second, calls = asyncio.run(scenario())
        self.assertEqual(calls, 1)
        self.assertIsInstance(first, RuntimeError)
        self.assertIsInstance(second, RuntimeError)
        self.assertFalse(_amazon_inflight_payloads)

    def test_mcp_pool_cooldowns_are_independent(self):
        rate_limited = mcp_response({"success": False, "msg": "认证请求过于频繁，请稍后重试"})
        client = AsyncMock()
        client.post.side_effect = [rate_limited, rate_limited]
        with patch.dict(os.environ, {
            "LINGXING_MCP_KEY": "primary-test-key",
            "LINGXING_MCP_KEY2": "secondary-test-key",
        }), patch.object(app_module, "LINGXING_MCP_MIN_REQUEST_INTERVAL_SECONDS", 0.0), \
             patch.object(app_module, "LINGXING_MCP_RATE_LIMIT_COOLDOWN_SECONDS", 20.0):
            try:
                with self.assertRaisesRegex(RuntimeError, "认证请求过于频繁"):
                    asyncio.run(lingxing_mcp_raw("action", {}, client))
                self.assertEqual(len(app_module._lingxing_mcp_key_states), 2)
                self.assertTrue(all(
                    state["cooldown_until"] > time.monotonic()
                    for state in app_module._lingxing_mcp_key_states.values()
                ))
                with self.assertRaisesRegex(RuntimeError, "冷却中"):
                    asyncio.run(lingxing_mcp_raw("action", {}, client))
            finally:
                reset_mcp_test_state()
        self.assertEqual(client.post.call_count, 2)

    def test_mcp_shop_catalog_concurrent_calls_are_deduplicated(self):
        call = AsyncMock(return_value=[{"sid": 14292, "profile_id": "profile-1"}])

        async def fetch_all():
            return await asyncio.gather(*(
                lingxing_mcp_shop_rows(AsyncMock()) for _ in range(5)
            ))

        with patch("app.lingxing_mcp_call", new=call):
            rows_groups = asyncio.run(fetch_all())
        self.assertEqual(rows_groups, [[{"sid": 14292, "profile_id": "profile-1"}]] * 5)
        self.assertEqual(call.await_count, 1)

    def test_mcp_campaign_report_paginates_to_records_filtered(self):
        shops_response = mcp_response({"success": True, "data": [{"sid": 14292, "profile_id": "profile-1"}]})
        batches = []
        for page in range(3):
            start = page * 100 + 1
            count = 100 if page < 2 else 8
            rows = [{"campaign_id": str(index), "campaign_name": f"Campaign {index}", "sponsored_type": "SP"} for index in range(start, start + count)]
            if page == 0:
                rows.insert(0, {"clicks": 999999})
            batches.append(mcp_response({"success": True, "data": {"recordsFiltered": 208, "data": rows}}))
        client = AsyncMock()
        client.post.side_effect = [
            shops_response,
            *batches,
        ]
        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-key"}):
            _reset_lingxing_mcp_metadata_cache()
            result = asyncio.run(fetch_mcp_campaign_report(14292, date(2026, 9, 7), date(2026, 9, 13), client))
            _reset_lingxing_mcp_metadata_cache()
        self.assertEqual(len(result.rows), 208)
        self.assertEqual(result.expected, 208)
        self.assertEqual(result.pages, 3)
        self.assertTrue(result.complete)

    def test_mcp_campaign_short_final_page_is_complete_without_total_count(self):
        shops_response = mcp_response({"success": True, "data": [{"sid": 14292, "profile_id": "profile-1"}]})
        first_rows = [{"campaign_id": str(index), "campaign_name": f"Campaign {index}", "sponsored_type": "SP"} for index in range(1, 101)]
        first_rows.insert(0, {"clicks": 999999})
        second_rows = [{"campaign_id": str(index), "campaign_name": f"Campaign {index}", "sponsored_type": "SP"} for index in range(101, 108)]
        batches = [
            mcp_response({"success": True, "data": {"data": first_rows}}),
            mcp_response({"success": True, "data": {"data": second_rows}}),
        ]
        client = AsyncMock()
        client.post.side_effect = [
            shops_response,
            *batches,
        ]
        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-key"}):
            _reset_lingxing_mcp_metadata_cache()
            result = asyncio.run(fetch_mcp_campaign_report(14292, date(2026, 9, 7), date(2026, 9, 13), client))
            _reset_lingxing_mcp_metadata_cache()
        self.assertEqual(len(result.rows), 107)
        self.assertIsNone(result.expected)
        self.assertEqual(result.pages, 2)
        self.assertTrue(result.complete)
        self.assertEqual(result.error, "")

    def test_mcp_campaign_profile_missing_is_explicitly_incomplete(self):
        shops_response = mcp_response({"success": True, "data": [{"sid": 99999, "profile_id": "other"}]})
        client = AsyncMock()
        client.post.side_effect = [shops_response]
        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-key"}):
            _reset_lingxing_mcp_metadata_cache()
            result = asyncio.run(fetch_mcp_campaign_report(14292, date(2026, 9, 7), date(2026, 9, 13), client))
            _reset_lingxing_mcp_metadata_cache()
        self.assertFalse(result.profile_found)
        self.assertFalse(result.complete)
        self.assertIn("profile_id", result.error)

    def test_sb_video_is_classified_before_generic_sb(self):
        self.assertEqual(ad_report_type({"sponsored_type": "SB2", "creative_type": "VIDEO"}), "SBV")
        self.assertEqual(ad_report_type({"sponsored_type": "HSA", "creative_type": "video"}), "SBV")
        self.assertEqual(ad_report_type({"sponsored_type": "SB2", "creative_type": "PRODUCT_COLLECTION"}), "SB")
        self.assertEqual(ad_report_type({"sponsored_type": "SB2", "campaign_name": "US-TN10-C-SBV-MK-E"}), "SBV")
        self.assertEqual(ad_report_type({"sponsored_type": "SB2", "campaign_name": "US-TN10-C-SB-MK-E"}), "SB")

    def test_full_funnel_campaign_is_classified_as_ffc(self):
        self.assertEqual(ad_report_type({"ads_type": "ffc"}), "FFC")
        self.assertEqual(ad_report_type({"sponsored_type": "ffc"}), "FFC")
        self.assertEqual(ad_report_type({"sponsored_type": "FULL_FUNNEL"}), "FFC")

    def test_strategy_data_quality_reports_counts_and_type_presence(self):
        raw_rows = [
            {"sponsored_type": "SP"},
            {"sponsored_type": "SB2", "creative_type": "VIDEO"},
            {"sponsored_type": "SB2", "creative_type": "PRODUCT"},
            {"sponsored_type": "SD"},
        ]
        fetched = [(
            "美国", "US", raw_rows,
            [{
                "source": "mcp", "mcp_ok": True, "campaign_pages": 3,
                "campaign_rows": 4, "campaign_expected": 4,
                "profile_found": True, "complete": True, "errors": [],
            }],
        )]
        quality = _strategy_campaign_data_quality(fetched)
        self.assertTrue(quality["complete"])
        self.assertTrue(quality["types_present"])
        self.assertEqual(quality["type_counts"], {"SP": 1, "SB": 1, "SBV": 1, "SD": 1, "FFC": 0})
        self.assertEqual(quality["campaign_rows"], 4)
        self.assertEqual(quality["campaign_expected"], 4)

    def test_strategy_data_quality_accepts_ffc_without_requiring_it(self):
        raw_rows = [
            {"sponsored_type": "SP"},
            {"sponsored_type": "SB"},
            {"sponsored_type": "SBV"},
            {"sponsored_type": "SD"},
            {"ads_type": "ffc"},
        ]
        fetched = [(
            "美国", "US", raw_rows,
            [{
                "source": "mcp", "mcp_ok": True, "campaign_pages": 3,
                "campaign_rows": 5, "campaign_expected": 5,
                "profile_found": True, "complete": True, "errors": [],
            }],
        )]
        quality = _strategy_campaign_data_quality(fetched)
        self.assertTrue(quality["complete"])
        self.assertTrue(quality["campaign_inventory_complete"])
        self.assertTrue(quality["types_present"])
        self.assertEqual(quality["type_counts"], {"SP": 1, "SB": 1, "SBV": 1, "SD": 1, "FFC": 1})

    def test_strategy_data_quality_rejects_and_does_not_cache_untyped_campaigns(self):
        fetched = [(
            "美国", "US",
            [{"sponsored_type": "SP"}, {"campaign_id": "123", "name": "SB campaign"}],
            [{
                "source": "mcp", "mcp_ok": True, "campaign_pages": 1,
                "campaign_rows": 2, "campaign_expected": 2,
                "profile_found": True, "complete": True, "errors": [],
            }],
        )]
        quality = _strategy_campaign_data_quality(fetched)
        self.assertFalse(quality["complete"])
        self.assertFalse(quality["campaign_inventory_complete"])
        self.assertFalse(quality["cacheable"])
        self.assertIn("no recognizable ad type", quality["errors"][0])

    def test_strategy_untyped_campaign_diagnostic_is_bounded_and_redacted(self):
        diagnostic = _strategy_untyped_campaign_diagnostic({
            "campaign_id": "123",
            "campaign_name": "SB campaign",
            "sponsored_type": "",
            "creative_type": {"nested": "unknown-format"},
            "api_token": "must-not-appear",
            "nested": {"api_key": "must-not-appear"},
        })
        self.assertEqual(diagnostic["campaign_id"], "123")
        self.assertEqual(diagnostic["campaign_name"], "SB campaign")
        self.assertEqual(diagnostic["type_fields"]["sponsored_type"], "")
        self.assertEqual(diagnostic["type_fields"]["creative_type.nested"], "unknown-format")
        self.assertNotIn("must-not-appear", json.dumps(diagnostic, ensure_ascii=False))

    def test_strategy_board_fails_closed_for_non_rate_limit_errors(self):
        incomplete = CampaignReportResult(
            rows=[{"campaign_id": "sp-only", "sponsored_type": "SP"}],
            expected=None,
            pages=0,
            profile_found=False,
            complete=False,
            error="LingXing MCP profile_id not found for sid 14292",
        )
        fallback = AsyncMock()
        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-key"}), \
             patch("app.fetch_mcp_campaign_report", new=AsyncMock(return_value=incomplete)), \
             patch("app.fetch_ad_reports_range", new=fallback):
            with self.assertRaisesRegex(RuntimeError, "广告活动清单不完整"):
                asyncio.run(amazon_strategy_board_payload(
                    date(2026, 10, 5), date(2026, 10, 11),
                    ["美国"], {"US": {"sid": 14292}}, [],
                ))
        fallback.assert_not_called()

    def test_strategy_board_rate_limit_fails_closed_without_openapi_fallback(self):
        incomplete = CampaignReportResult(
            rows=[],
            expected=None,
            pages=0,
            profile_found=True,
            complete=False,
            error="LingXing MCP request failed: 认证请求过于频繁，请稍后重试",
        )
        fallback = AsyncMock()
        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-key"}), \
             patch("app.fetch_mcp_campaign_report", new=AsyncMock(return_value=incomplete)), \
             patch("app.fetch_ad_reports_range", new=fallback):
            with self.assertRaisesRegex(RuntimeError, "已阻止降级展示"):
                asyncio.run(amazon_strategy_board_payload(
                    date(2026, 10, 5), date(2026, 10, 11),
                    ["美国"], {"US": {"sid": 14292}}, [],
                ))
        fallback.assert_not_called()
        self.assertFalse(_amazon_cache)

    def test_openapi_product_fallback_is_never_marked_complete(self):
        quality = {
            "sources": {"openapi_fallback"}, "mcp_ok": False,
            "raw_rows": 12, "typed_rows": 12, "errors": ["MCP unavailable"],
        }
        result = _performance_data_quality(quality)
        self.assertEqual(result["source"], "openapi_fallback")
        self.assertFalse(result["mcp_ok"])
        self.assertFalse(result["complete"])
        self.assertTrue(result["typed_clicks_present"])

    def test_mcp_rate_limit_fails_closed_without_openapi_fallback(self):
        fallback = AsyncMock(return_value={"data": {"list": [{"asin": "B0TEST0001", "volume": 1, "net_amount": 10, "spend": 2}]}})
        quality = {}

        async def call():
            return await fetch_product_performance(
                101, date(2026, 9, 4), date(2026, 9, 4), "日",
                AsyncMock(), asyncio.Semaphore(1), None, "USD", quality,
            )

        error = RuntimeError("LingXing MCP request failed: 认证请求过于频繁，请稍后重试")
        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-key"}), \
             patch("app.lingxing_mcp_key", return_value="test-key"), \
             patch("app.fetch_mcp_product_performance", new=AsyncMock(side_effect=error)), \
             patch("app.lingxing_post", new=fallback):
            with self.assertRaisesRegex(RuntimeError, "已阻止降级展示"):
                asyncio.run(call())

        fallback.assert_not_awaited()
        result = _performance_data_quality(quality)
        self.assertEqual(result["source"], "mcp")
        self.assertFalse(result["complete"])
        self.assertIn("已阻止降级展示", result["errors"][0])

    def test_mcp_non_rate_limit_product_failure_fails_closed(self):
        fallback = AsyncMock(return_value={"data": {"list": [{"asin": "B0TEST0001", "volume": 1}]}})
        quality = {}

        async def call():
            return await fetch_product_performance(
                101, date(2026, 9, 4), date(2026, 9, 4), "日",
                AsyncMock(), asyncio.Semaphore(1), None, "USD", quality,
            )

        error = RuntimeError("LingXing MCP returned invalid business JSON")
        with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-key"}), \
             patch("app.lingxing_mcp_key", return_value="test-key"), \
             patch("app.fetch_mcp_product_performance", new=AsyncMock(side_effect=error)), \
             patch("app.lingxing_post", new=fallback):
            with self.assertRaisesRegex(RuntimeError, "invalid business JSON"):
                asyncio.run(call())

        fallback.assert_not_called()
        result = _performance_data_quality(quality)
        self.assertEqual(result["source"], "mcp")
        self.assertFalse(result["mcp_ok"])
        self.assertFalse(result["complete"])
        self.assertFalse(result["degraded"])

    def test_amazon_dashboard_fails_closed_on_product_rate_limit(self):
        env = {
            "LINGXING_MCP_KEY": "test-key",
            "LINGXING_SIDS_JSON": json.dumps({"US": {"sid": 101}}),
        }
        error = RuntimeError("LingXing MCP request failed: 认证请求过于频繁，请稍后重试")
        fallback = AsyncMock()
        with patch.dict(os.environ, env), \
             patch("app.fetch_mcp_product_performance", new=AsyncMock(side_effect=error)), \
             patch("app.lingxing_post", new=fallback), \
             patch("app.amazon_data_source_mapping_snapshot", return_value=ASIN_MAPPING), \
             TestClient(app_module.app, raise_server_exceptions=False) as client:
            response = client.get(
                "/api/amazon/dashboard",
                params={
                    "comparison": "日",
                    "start_date": "2026-09-04",
                    "end_date": "2026-09-04",
                    "site": "美国",
                },
            )

        self.assertEqual(response.status_code, 429)
        fallback.assert_not_awaited()
        self.assertIn("已阻止降级展示", response.json()["detail"])

    def test_campaign_name_reads_nested_campaign_objects(self):
        self.assertEqual(
            strategy_campaign_name({"campaign": {"details": {"campaignTitle": "真实活动名称"}}}),
            "真实活动名称",
        )

    def test_zero_typed_breakdown_does_not_replace_generic_totals(self):
        raw = {"clicks": 4227, "ad_order_quantity": 200}
        totals = product_performance_ad_totals(raw)
        self.assertNotIn("clicks", totals)
        self.assertNotIn("ad_orders", totals)

    def test_zero_filled_typed_breakdown_is_marked_unavailable(self):
        raw = {
            "clicks": 4227,
            "ad_clicks_sp": 0,
            "shared_ad_clicks_sb": 0,
            "shared_ad_clicks_sbv": 0,
            "ad_clicks_sd": 0,
        }
        breakdown = product_performance_ad_breakdown(raw)
        self.assertTrue(all(breakdown[key]["clicks"] is None for key in ("sp", "sb", "sbv", "sd")))

    def test_typed_money_breakdown_is_scaled_to_generic_total(self):
        raw = {
            "spend": 100,
            "ad_sales_amount": 160,
            "ads_sp_cost": 500,
            "shared_ads_sb_cost": 250,
            "shared_ads_sbv_cost": 150,
            "ads_sd_cost": 100,
            "ads_sp_sales": 800,
            "shared_ads_sb_sales": 400,
            "shared_ads_sbv_sales": 240,
            "ads_sd_sales": 160,
        }
        breakdown = product_performance_ad_breakdown(raw)
        self.assertEqual(breakdown["sp"]["ad_cost"], 50)
        self.assertEqual(breakdown["sb"]["ad_cost"], 25)
        self.assertEqual(breakdown["sbv"]["ad_cost"], 15)
        self.assertEqual(breakdown["sd"]["ad_cost"], 10)
        self.assertAlmostEqual(sum(item["ad_cost"] for item in breakdown.values()), 100)
        self.assertAlmostEqual(sum(item["ad_sales"] for item in breakdown.values()), 160)

    def test_partial_typed_money_breakdown_is_not_scaled(self):
        raw = {
            "spend": 100,
            "ads_sp_cost": 50,
            "shared_ads_sb_cost": 25,
        }
        breakdown = product_performance_ad_breakdown(raw)
        self.assertTrue(all(breakdown[key]["ad_cost"] is None for key in ("sp", "sb", "sbv", "sd")))

    def test_positive_generic_money_with_zero_typed_total_is_unavailable(self):
        raw = {
            "spend": 100,
            "ads_sp_cost": 0,
            "shared_ads_sb_cost": 0,
            "shared_ads_sbv_cost": 0,
            "ads_sd_cost": 0,
        }
        breakdown = product_performance_ad_breakdown(raw)
        self.assertTrue(all(breakdown[key]["ad_cost"] is None for key in ("sp", "sb", "sbv", "sd")))

    def test_partial_typed_breakdown_keeps_generic_total(self):
        raw = {
            "clicks": 20,
            "ad_units": 8,
            "ad_orders": 6,
            "ad_clicks_sp": 10,
            "shared_ad_clicks_sb": 3,
            "ads_sp_sales_volume_quantity": 4,
            "shared_ads_sb_sales_volume_quantity": 1,
            "ad_order_quantity_sp": 3,
            "shared_ad_order_quantity_sb": 1,
        }
        totals = product_performance_ad_totals(raw)
        self.assertNotIn("clicks", totals)
        self.assertNotIn("ad_units", totals)
        self.assertNotIn("ad_orders", totals)

        breakdown = product_performance_ad_breakdown(raw)
        self.assertEqual(breakdown["sp"]["clicks"], 10)
        self.assertEqual(breakdown["sb"]["clicks"], 3)
        self.assertIsNone(breakdown["sbv"]["clicks"])
        self.assertIsNone(breakdown["sd"]["clicks"])
        self.assertFalse(product_performance_typed_clicks_present(raw))


    def test_business_access_does_not_require_key_for_internal_app(self):
        self.assertIsNone(require_business_access(None))
        self.assertIsNone(require_business_access("legacy-key"))

    def test_strategy_note_conflict_recognizes_the_same_query_editor(self):
        stale_cloud_item = SimpleNamespace(
            updated_at=datetime(2026, 9, 22, tzinfo=timezone.utc),
            updated_by=None,
        )
        editor_token = app_module._dashboard_request_editor.set("alice")
        try:
            with self.assertRaises(app_module.HTTPException) as unknown_editor:
                app_module.ensure_edit_freshness(stale_cloud_item, None)
            self.assertEqual(unknown_editor.exception.status_code, 409)
        finally:
            app_module._dashboard_request_editor.reset(editor_token)

        database = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(database, tables=[app_module.AmazonStrategyNote.__table__])
        factory = sessionmaker(bind=database, expire_on_commit=False)
        week_start = "2026-09-14"
        series = AMAZON_SERIES[0]
        strategy = AMAZON_STRATEGY_OPTIONS[0]
        item = {"site_code": "US", "series": series, "strategy": strategy, "note": "first"}
        payload = {"week_start": week_start, "items": [item]}
        with patch.object(app_module, "_engine", database), \
             patch.object(app_module, "_session_factory", factory), \
             patch.dict(os.environ, {"SYNC_API_KEY": "test-key"}), \
             TestClient(app_module.app) as client:
            first = client.post(
                "/api/amazon/strategy-board/notes/batch",
                json=payload,
                headers={"X-Sync-Key": "test-key"},
                params={"dashboard_editor": "alice"},
            )
            self.assertEqual(first.status_code, 200)
            self.assertEqual(first.json()["updated_by"], "alice")

            # The browser client sends its editor as a query parameter. A stale
            # base version written by that same editor is not a cross-user conflict.
            second_payload = {
                "week_start": week_start,
                "items": [{**item, "note": "second"}],
                "base_updated_at": "2020-01-01T00:00:00+00:00",
            }
            second = client.post(
                "/api/amazon/strategy-board/notes/batch",
                json=second_payload,
                headers={"X-Sync-Key": "test-key"},
                params={"dashboard_editor": "alice"},
            )
            self.assertEqual(second.status_code, 200)
            self.assertEqual(second.json()["updated_by"], "alice")

            different_editor = client.post(
                "/api/amazon/strategy-board/notes/batch",
                json=second_payload,
                headers={"X-Sync-Key": "test-key"},
                params={"dashboard_editor": "bob"},
            )
            self.assertEqual(different_editor.status_code, 409)
            self.assertEqual(different_editor.json()["detail"]["code"], "edit_conflict")
            self.assertEqual(different_editor.json()["detail"]["updated_by"], "alice")

        with Session(database) as db:
            saved = db.scalar(app_module.select(app_module.AmazonStrategyNote).where(
                app_module.AmazonStrategyNote.week_start == date(2026, 9, 14),
                app_module.AmazonStrategyNote.site_code == "US",
                app_module.AmazonStrategyNote.series == series,
                app_module.AmazonStrategyNote.strategy == strategy,
            ))
            self.assertEqual(saved.note, "second")
            self.assertEqual(saved.updated_by, "alice")

    def test_dashboard_write_token_is_short_lived_and_header_compatible(self):
        origin = "https://ideadock.shuidihuzhu.com"
        with patch.dict(os.environ, {"SYNC_API_KEY": "test-key"}):
            issued = issue_dashboard_write_token("%E7%BC%96%E8%BE%91%E8%80%85-abc", origin, now=1_000)
            self.assertEqual(issued["editor"], "编辑者-abc")
            self.assertTrue(dashboard_write_token_valid(issued["token"], "%E7%BC%96%E8%BE%91%E8%80%85-abc", origin, now=1_001))
            # 旧版/代理场景下，编辑者 Header 可能在原始编码和解码文本之间变化。
            # 令牌仍绑定来源与有效期，编辑者只作为审计信息，不作为身份凭证。
            self.assertTrue(dashboard_write_token_valid(issued["token"], "编辑者-abc", origin, now=1_001))
            self.assertFalse(dashboard_write_token_valid(issued["token"], "%E7%BC%96%E8%BE%91%E8%80%85-abc", "https://example.test", now=1_001))
            self.assertFalse(dashboard_write_token_valid(issued["token"], "%E7%BC%96%E8%BE%91%E8%80%85-abc", origin, now=2_901))
            issued_parts = issued["token"].rsplit(".", 1)
            tampered_signature = ("A" if not issued_parts[1].startswith("A") else "B") + issued_parts[1][1:]
            self.assertFalse(dashboard_write_token_valid(
                f"{issued_parts[0]}.{tampered_signature}",
                "%E7%BC%96%E8%BE%91%E8%80%85-abc",
                origin,
                now=1_001,
            ))

            with TestClient(app_module.app) as client:
                denied = client.get("/api/dashboard/write-token", headers={
                    "Origin": "https://example.test",
                    "X-Dashboard-Editor": "pytest",
                })
                self.assertEqual(denied.status_code, 403)

                response = client.get("/api/dashboard/write-token", headers={
                    "Origin": origin,
                    "X-Dashboard-Editor": "%E7%BC%96%E8%BE%91%E8%80%85-abc",
                })
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["Cache-Control"], "no-store, no-cache, must-revalidate, max-age=0")
                self.assertEqual(response.headers["Pragma"], "no-cache")
                self.assertEqual(response.headers["Expires"], "0")
                self.assertIn("Origin", response.headers.get("Vary", ""))
                token = response.json()["token"]

                query_response = client.get(
                    "/api/dashboard/write-token",
                    headers={"Origin": origin},
                    params={"editor": "%E7%BC%96%E8%BE%91%E8%80%85-abc"},
                )
                self.assertEqual(query_response.status_code, 200)
                self.assertEqual(query_response.json()["editor"], "编辑者-abc")

                simple_accepted = client.post(
                    "/api/keyword-dashboard/terms",
                    content="{}",
                    headers={"Origin": origin, "Content-Type": "text/plain;charset=UTF-8"},
                    params={
                        "dashboard_editor": "%E7%BC%96%E8%BE%91%E8%80%85-abc",
                        "dashboard_write_token": query_response.json()["token"],
                    },
                )
                self.assertEqual(simple_accepted.status_code, 422)

                accepted = client.post("/api/keyword-dashboard/terms", json={}, headers={
                    "Origin": origin,
                    "X-Dashboard-Editor": "%E7%BC%96%E8%BE%91%E8%80%85-abc",
                    "X-Dashboard-Write-Token": token,
                })
                self.assertEqual(accepted.status_code, 422)

                # Browsers reject non-ISO-8859-1 header values. The frontend must
                # percent-encode them, so only the encoded form is valid on the wire.
                rejected_editor = client.post("/api/keyword-dashboard/terms", json={}, headers={
                    "Origin": origin,
                    "X-Dashboard-Editor": "another-editor",
                    "X-Dashboard-Write-Token": token,
                })
                self.assertEqual(rejected_editor.status_code, 401)

    def test_strategy_and_series_must_be_set_together(self):
        self.assertIn("bundle", AMAZON_STRATEGY_OPTIONS)
        validate_strategy_series("/", "")
        validate_strategy_series("品类词", "TN10系列（主链接）汇总")
        with self.assertRaises(Exception):
            validate_strategy_series("品类词", "")
        with self.assertRaises(Exception):
            validate_strategy_series("/", "TN10系列（主链接）汇总")

    def test_strategy_groups_keep_unassigned_campaigns_visible(self):
        series = AMAZON_SERIES[0]
        week = date(2026, 9, 7)
        metrics = lambda clicks: {"impressions": clicks * 10, "clicks": clicks, "ad_cost": clicks * 0.5, "ad_sales": clicks * 2, "ad_units": clicks, "ad_orders": clicks}
        aggregate = {
            ("US", "100", "assigned"): {"site": "美国", "site_code": "US", "store_sid": "100", "store_name": "Shop", "campaign_id": "assigned", "campaign_name": "Assigned", "ad_type": "SP", "currency": "USD", "metrics": metrics(10)},
            ("US", "100", "legacy-empty-series"): {"site": "美国", "site_code": "US", "store_sid": "100", "store_name": "Shop", "campaign_id": "legacy-empty-series", "campaign_name": "Legacy", "ad_type": "SP", "currency": "USD", "metrics": metrics(8)},
            ("US", "100", "unclassified"): {"site": "美国", "site_code": "US", "store_sid": "100", "store_name": "Shop", "campaign_id": "unclassified", "campaign_name": "Unclassified", "ad_type": "SP", "currency": "USD", "metrics": metrics(5)},
        }
        assignments = {
            ("US", "100", "assigned"): {"strategy": "品类词", "series": series, "product": "", "campaign_name": "Assigned", "store_name": "Shop"},
            ("US", "100", "legacy-empty-series"): {"strategy": "竞品词", "series": "", "product": "", "campaign_name": "Legacy", "store_name": "Shop"},
        }
        notes = {(week, "US", series, "品类词"): "Keep the note"}
        groups = amazon_strategy_board_groups(aggregate, assignments, notes, ["美国"], None, week)

        self.assertEqual([(group["strategy"], group["series"]) for group in groups], [("品类词", series), ("竞品词", ""), ("/", "")])
        self.assertEqual([len(group["campaigns"]) for group in groups], [1, 1, 1])
        self.assertEqual(groups[0]["note"], "Keep the note")

    def test_strategy_order_and_unit_counts_reach_groups_and_campaigns(self):
        series = AMAZON_SERIES[0]
        aggregate = {}
        assignments = {}
        for campaign_id, orders, units in [("one", 2, 5), ("two", 3, 7)]:
            key = ("US", "100", campaign_id)
            aggregate[key] = {
                "site": "美国", "store_name": "Shop", "campaign_name": campaign_id,
                "ad_type": "SP", "currency": "USD",
                "metrics": {"clicks": 10, "ad_cost": 20, "ad_sales": 100,
                            "ad_orders": orders, "ad_units": units},
            }
            assignments[key] = {"strategy": "品类词", "series": series}
        groups = amazon_strategy_board_groups(aggregate, assignments, {}, ["美国"], {series}, date(2026, 9, 7))
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["metrics"]["ad_orders"], 5)
        self.assertEqual(groups[0]["metrics"]["ad_units"], 12)
        self.assertEqual(groups[0]["metrics"]["ad_cvr"], 0.25)
        self.assertEqual([(item["ad_orders"], item["ad_units"]) for item in groups[0]["campaigns"]], [(2, 5), (3, 7)])
        empty = finalize_strategy_metrics({})
        self.assertEqual((empty["ad_orders"], empty["ad_units"]), (0, 0))
        self.assertIsNone(empty["ad_cvr"])

    def test_japan_uses_both_named_shops(self):
        accounts = amazon_sid_accounts("日本", {"JP": {"sid": 100}}, [
            {"sid": 100, "country": "日本", "name": "Comu-JP"},
            {"sid": 200, "country": "日本", "name": "Comulytic-JP"},
        ])
        self.assertEqual([item["sid"] for item in accounts], [100, 200])

    def test_product_performance_asins_match_any_array_entry(self):
        self.assertEqual(
            amazon_product("US", [
                {"asin": "UNMAPPED"},
                {"asin": "B0G1XQ3H4H", "sid": 123},
            ]),
            "TN10-主链接-黑色",
        )

    def test_product_performance_nested_asins_are_supported(self):
        self.assertEqual(
            amazon_product("US", {"asins": [{"ASIN": "B0G1YMLFSZ"}]}),
            "TN10-小链接-银色",
        )

    def test_tn20_main_red_product_name_is_used_by_api_mapping(self):
        self.assertIn("TN20-主链接-红", AMAZON_PRODUCTS)
        self.assertNotIn("TN20-主链接-樱桃红", AMAZON_PRODUCTS)
        self.assertEqual(amazon_product("US", "B0H8SZZN8X"), "TN20-主链接-红")
        self.assertEqual(amazon_series("TN20-主链接-红"), "TN20系列（主链接）汇总")

    def test_canada_tn20_main_and_small_asins_use_explicit_mapping(self):
        expected = {
            "B0G1XQ3H4H": ("TN10-主链接-黑色", "TN10系列（主链接）汇总"),
            "B0G1YMLFSZ": ("TN10-主链接-银色", "TN10系列（主链接）汇总"),
            "B0G1YCTVJG": ("TN10-主链接-橙色", "TN10系列（主链接）汇总"),
            "B0H8NCJLMD": ("TN20-主链接-黑色", "TN20系列（主链接）汇总"),
            "B0H8RSZHB3": ("TN20-主链接-银色", "TN20系列（主链接）汇总"),
            "B0H8S2TK5K": ("TN20-主链接-红", "TN20系列（主链接）汇总"),
            "B0H94CHVCN": ("TN20-小链接-黑色", "TN20系列（小链接）汇总"),
            "B0H94MYQP3": ("TN20-小链接-银色", "TN20系列（小链接）汇总"),
            "B0H94QM3TZ": ("TN20-小链接-樱桃红", "TN20系列（小链接）汇总"),
        }
        self.assertEqual(set(ASIN_MAPPING["CA"]), set(expected))
        for asin, (product, series) in expected.items():
            self.assertEqual(amazon_product("CA", asin), product)
            self.assertEqual(amazon_series(product), series)

    def test_sales_scope_merges_current_and_future_tn20_variants(self):
        products, series = amazon_sales_scope("TN20")
        self.assertIn("TN20-主链接-黑色", products)
        self.assertIn("TN20-小链接-樱桃红", products)
        self.assertIn("TN20系列（主链接）汇总", series)
        self.assertIn("TN20系列（小链接）汇总", series)

    def test_tn20_small_series_is_part_of_campaign_series_catalog(self):
        self.assertIn(AMAZON_SALES_TN20_SMALL_SERIES, AMAZON_SERIES)
        self.assertEqual(amazon_series("TN20-小链接-樱桃红"), AMAZON_SALES_TN20_SMALL_SERIES)
        validate_strategy_series("品类词", AMAZON_SALES_TN20_SMALL_SERIES)

    def test_sales_completion_uses_requested_business_rules(self):
        self.assertEqual(amazon_sales_completion("units", 100, 90)["status"], "green")
        self.assertEqual(amazon_sales_completion("units", 100, 110)["status"], "red")
        self.assertEqual(amazon_sales_completion("units", 100, 100)["status"], "gray")
        self.assertEqual(amazon_sales_completion("cpc", 1, 0.8)["status"], "red")
        self.assertEqual(amazon_sales_completion("cpc", 1, 1.2)["status"], "green")
        self.assertEqual(amazon_sales_completion("cpc", 1, 1)["status"], "gray")
        self.assertEqual(amazon_sales_completion("ad_units", 100, 110)["status"], "red")
        self.assertEqual(amazon_sales_completion("ad_units", 100, 90)["status"], "green")
        self.assertEqual(amazon_sales_completion("ad_units", 100, 100)["status"], "gray")
        self.assertEqual(amazon_sales_completion("units", None, 90), {"value": None, "status": ""})
        self.assertEqual(amazon_sales_completion("units", 100, None), {"value": None, "status": ""})

    def test_sales_target_number_validates_nonnegative_finite_values(self):
        self.assertIsNone(amazon_sales_target_number(None))
        self.assertIsNone(amazon_sales_target_number(""))
        self.assertEqual(amazon_sales_target_number("12.5"), 12.5)

    def test_sales_targets_only_accept_the_five_manual_inputs(self):
        self.assertEqual(AMAZON_SALES_TARGET_FIELDS, ("units", "aov", "cpc", "ad_sales_share", "ad_cvr"))
        for invalid in (-1, "abc", float("inf")):
            with self.assertRaises(ValueError):
                amazon_sales_target_number(invalid)

    def test_sales_target_number_accepts_percent_strings(self):
        self.assertEqual(amazon_sales_target_number("10%"), 0.1)
        self.assertEqual(amazon_sales_target_number("20 %"), 0.2)
        self.assertEqual(amazon_sales_target_number("12.5"), 12.5)

    def test_sales_targets_are_numeric_after_database_round_trip(self):
        item = SimpleNamespace(
            **{f"target_{key}": Decimal("10") if key == "units" else None
               for key in AMAZON_SALES_TARGET_FIELDS}
        )
        values = amazon_sales_target_values(item)
        self.assertIsInstance(values["units"], float)
        self.assertEqual(values["units"], 10.0)

    def test_sales_dashboard_site_scope_is_validated(self):
        self.assertEqual(amazon_sales_selected_sites("美国"), ["美国"])
        self.assertEqual(amazon_sales_selected_sites(AMAZON_SALES_ALL_SITES), list(AMAZON_SITE_CODES))
        self.assertEqual(
            amazon_sales_selected_sites(AMAZON_SALES_EUROPE, include_regions=True),
            list(AMAZON_SALES_EUROPE_SITES),
        )
        with self.assertRaisesRegex(ValueError, "站点无效"):
            amazon_sales_selected_sites("火星", include_regions=True)
        with self.assertRaisesRegex(ValueError, "站点无效"):
            amazon_sales_selected_sites(AMAZON_SALES_EUROPE)

    def test_dashboard_site_parser_rejects_scope_widening_values(self):
        self.assertEqual(amazon_dashboard_selected_sites(["美国"]), ["美国"])
        self.assertEqual(amazon_dashboard_selected_sites(["美国,加拿大"]), ["美国", "加拿大"])
        self.assertEqual(amazon_dashboard_sites_or_all([]), list(AMAZON_SITE_CODES))
        with self.assertRaisesRegex(ValueError, "站点参数无效"):
            amazon_dashboard_selected_sites([""])
        with self.assertRaisesRegex(ValueError, "不支持的 Amazon 站点"):
            amazon_dashboard_selected_sites(["火星"])

    def test_dashboard_key_lanes_split_keys_and_lend_idle_ones(self):
        digests = ["aaaa", "bbbb", "cccc"]
        lanes = app_module._lingxing_lane_activity
        original = dict(lanes)
        try:
            # Page open: both boards are loading, each keeps its own keys.
            lanes.update({"summary": 1, "strategy": 1})
            self.assertEqual(app_module._lingxing_lane_keys(digests, "summary"), ["aaaa", "bbbb"])
            self.assertEqual(app_module._lingxing_lane_keys(digests, "strategy"), ["cccc"])
            self.assertEqual(app_module._lingxing_lane_keys(digests, "chart"), [])

            # The strategy board finished first: its key is lent to the summary.
            lanes.update({"summary": 1, "strategy": 0})
            self.assertEqual(app_module._lingxing_lane_keys(digests, "summary"), ["aaaa", "bbbb", "cccc"])
            self.assertEqual(app_module._lingxing_lane_keys(digests, "chart"), [])

            # The summary board finished first instead: its keys are lent to strategy.
            lanes.update({"summary": 0, "strategy": 1})
            self.assertEqual(app_module._lingxing_lane_keys(digests, "strategy"), ["cccc", "aaaa", "bbbb"])
            self.assertEqual(app_module._lingxing_lane_keys(digests, "chart"), [])

            # Both boards are idle: the chart may use every key.
            lanes.update({"summary": 0, "strategy": 0})
            self.assertEqual(app_module._lingxing_lane_keys(digests, "chart"), digests)
            self.assertEqual(app_module._lingxing_lane_keys(digests, "summary"), ["aaaa", "bbbb", "cccc"])
        finally:
            lanes.clear()
            lanes.update(original)

    def test_dashboard_key_lane_context_counts_inflight_requests(self):
        lanes = app_module._lingxing_lane_activity
        original = dict(lanes)
        try:
            self.assertEqual(app_module._lingxing_dashboard_lane.get(), "")
            with app_module.lingxing_dashboard_lane("summary"):
                self.assertEqual(app_module._lingxing_dashboard_lane.get(), "summary")
                self.assertEqual(lanes["summary"], original["summary"] + 1)
                with app_module.lingxing_dashboard_lane("strategy"):
                    self.assertEqual(lanes["strategy"], original["strategy"] + 1)
                self.assertEqual(lanes["strategy"], original["strategy"])
            self.assertEqual(lanes["summary"], original["summary"])
            # The counter is released even when the body raises.
            with self.assertRaises(ValueError):
                with app_module.lingxing_dashboard_lane("chart"):
                    raise ValueError("boom")
            self.assertEqual(lanes["summary"], original["summary"])
            self.assertEqual(lanes["strategy"], original["strategy"])
        finally:
            lanes.clear()
            lanes.update(original)

    def test_single_key_degrades_every_lane_to_that_key(self):
        lanes = app_module._lingxing_lane_activity
        original = dict(lanes)
        try:
            lanes.update({"summary": 1, "strategy": 1})
            for lane in ("summary", "strategy"):
                self.assertEqual(app_module._lingxing_lane_keys(["only"], lane), ["only"])
            # With one key both boards still share it; only the chart keeps waiting.
            self.assertEqual(app_module._lingxing_lane_keys(["only"], "chart"), [])
            lanes.update({"summary": 0, "strategy": 0})
            self.assertEqual(app_module._lingxing_lane_keys(["only"], "chart"), ["only"])
        finally:
            lanes.clear()
            lanes.update(original)

    def test_tn20_case_is_its_own_model_series_and_product(self):
        # 型号 / 系列 / 产品同名，并且不会被并入 TN20。
        self.assertIn(app_module.AMAZON_CASE_PRODUCT, AMAZON_PRODUCTS)
        self.assertIn(app_module.AMAZON_CASE_SERIES, AMAZON_SERIES)
        self.assertIn(app_module.AMAZON_CASE_MODEL, app_module.AMAZON_SALES_MODEL_CHOICES)
        self.assertEqual(amazon_series(app_module.AMAZON_CASE_PRODUCT), app_module.AMAZON_CASE_SERIES)
        self.assertEqual(app_module.amazon_data_source_model(app_module.AMAZON_CASE_PRODUCT), app_module.AMAZON_CASE_MODEL)
        self.assertEqual(app_module.amazon_sales_series_model(app_module.AMAZON_CASE_SERIES), app_module.AMAZON_CASE_MODEL)
        self.assertEqual(
            amazon_sales_scope(app_module.AMAZON_CASE_MODEL),
            ({app_module.AMAZON_CASE_PRODUCT}, {app_module.AMAZON_CASE_SERIES}),
        )
        tn20_products, tn20_series = amazon_sales_scope("TN20")
        self.assertNotIn(app_module.AMAZON_CASE_PRODUCT, tn20_products)
        self.assertNotIn(app_module.AMAZON_CASE_SERIES, tn20_series)
        all_products, all_series = amazon_sales_scope(AMAZON_SALES_ALL_MODEL)
        self.assertIn(app_module.AMAZON_CASE_PRODUCT, all_products)
        self.assertIn(app_module.AMAZON_CASE_SERIES, all_series)

    def test_sales_dashboard_all_model_scope_includes_every_product(self):
        products, series = amazon_sales_scope(AMAZON_SALES_ALL_MODEL)
        self.assertEqual(products, set(AMAZON_PRODUCTS))
        self.assertIn(AMAZON_SERIES[0], series)
        self.assertIn(AMAZON_SALES_TN20_SMALL_SERIES, series)

    def test_sales_dashboard_currency_follows_site_scope(self):
        self.assertEqual(amazon_sales_currency(amazon_sales_selected_sites("全部站点")), "USD")
        self.assertEqual(amazon_sales_currency(amazon_sales_selected_sites("美国")), "USD")
        self.assertEqual(amazon_sales_currency(amazon_sales_selected_sites("德国")), "EUR")
        self.assertEqual(amazon_sales_currency(amazon_sales_selected_sites("日本")), "JPY")

    def test_europe_sales_scope_only_aggregates_unit_targets(self):
        items = [
            SimpleNamespace(site="英国", target_units=Decimal("10"), target_cpc=Decimal("0.8")),
            SimpleNamespace(site="德国", target_units=Decimal("15"), target_cpc=Decimal("0.7")),
            SimpleNamespace(site="法国", target_units=None, target_cpc=Decimal("0.6")),
            SimpleNamespace(site="美国", target_units=Decimal("999"), target_cpc=Decimal("0.5")),
        ]
        targets = amazon_sales_europe_target_values(items)
        self.assertEqual(targets["units"], 25)
        self.assertIsNone(targets["cpc"])
        self.assertIsNone(targets["aov"])
        self.assertIsNone(targets["ad_sales_share"])
        self.assertIsNone(targets["ad_cvr"])

    def test_europe_sales_scope_treats_missing_country_targets_as_zero(self):
        items = [
            SimpleNamespace(site="英国", target_units=Decimal("10")),
            SimpleNamespace(site="德国", target_units=None),
        ]
        self.assertEqual(amazon_sales_europe_target_values(items)["units"], 10)
        self.assertEqual(amazon_sales_europe_target_values([])["units"], 0)

        payload = amazon_sales_country_target_payload(items)
        self.assertEqual([item["site"] for item in payload], list(AMAZON_SITE_CODES))
        by_site = {item["site"]: item["targets"] for item in payload}
        self.assertEqual(by_site["英国"]["units"], 10)
        self.assertIsNone(by_site["法国"]["units"])

    def test_quick_target_bulk_payload_requires_every_country_and_allows_empty(self):
        items = [{"site": site, "target_units": 10 if site == "美国" else None} for site in AMAZON_SITE_ORDER]
        normalized = amazon_sales_bulk_unit_targets(items)
        self.assertEqual(normalized["美国"], 10)
        self.assertIsNone(normalized["英国"])
        with self.assertRaisesRegex(ValueError, "缺少站点"):
            amazon_sales_bulk_unit_targets(items[:-1])
        with self.assertRaisesRegex(ValueError, "站点重复"):
            amazon_sales_bulk_unit_targets([*items, {"site": "美国", "target_units": 2}])

    def test_monthly_quick_target_bulk_endpoint_preserves_other_targets(self):
        database = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(database, tables=[AmazonMonthlyTarget.__table__])
        factory = sessionmaker(bind=database, expire_on_commit=False)
        with Session(database) as db:
            db.add(AmazonMonthlyTarget(
                year=2026, month=9, model="TN10", site="英国",
                target_aov=Decimal("99.5"), target_cpc=Decimal("0.8"),
                updated_at=datetime(2026, 9, 17, tzinfo=timezone.utc),
            ))
            db.commit()

        items = [
            {"site": site, "target_units": 10 if site in AMAZON_SALES_EUROPE_SITES else None}
            for site in AMAZON_SITE_CODES
        ]
        with patch.object(app_module, "_engine", database), \
             patch.object(app_module, "_session_factory", factory), \
             patch.dict(os.environ, {"SYNC_API_KEY": "test-key"}), \
             TestClient(app_module.app) as client:
            response = client.post("/api/amazon/sales-dashboard/targets/bulk", json={
                "year": 2026, "month": 9, "model": "TN10", "items": items,
                "base_updated_at": "2026-09-17T00:00:00+00:00",
            }, headers={"X-Sync-Key": "test-key", "X-Dashboard-Editor": "pytest"})

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        by_site = {item["site"]: item["targets"] for item in body["country_targets"]}
        self.assertEqual(by_site["英国"]["units"], 10)
        self.assertEqual(by_site["英国"]["aov"], 99.5)
        self.assertEqual(by_site["英国"]["cpc"], 0.8)
        self.assertIsNone(by_site["美国"]["units"])

        with Session(database) as db:
            saved = list(db.scalars(app_module.select(AmazonMonthlyTarget).where(
                AmazonMonthlyTarget.year == 2026,
                AmazonMonthlyTarget.month == 9,
                AmazonMonthlyTarget.model == "TN10",
            )))
        self.assertEqual(
            amazon_sales_europe_target_values(saved)["units"],
            10 * len(AMAZON_SALES_EUROPE_SITES),
        )
        self.assertEqual({str(item.site) for item in saved if item.target_aov is not None}, {"英国"})

    def test_weekly_quick_target_bulk_endpoint_writes_every_country(self):
        database = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(database, tables=[AmazonWeeklyTarget.__table__])
        factory = sessionmaker(bind=database, expire_on_commit=False)
        items = [
            {"site": site, "target_units": 3 if site in AMAZON_SALES_EUROPE_SITES else None}
            for site in AMAZON_SITE_CODES
        ]
        with patch.object(app_module, "_engine", database), \
             patch.object(app_module, "_session_factory", factory), \
             patch.dict(os.environ, {"SYNC_API_KEY": "test-key"}), \
             TestClient(app_module.app) as client:
            response = client.post("/api/amazon/sales-dashboard/weekly/targets/bulk", json={
                "week_start": "2026-09-14", "model": "TN20", "items": items,
            }, headers={"X-Sync-Key": "test-key", "X-Dashboard-Editor": "pytest"})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        with Session(database) as db:
            values = {
                str(item.site): item.target_units
                for item in db.scalars(app_module.select(AmazonWeeklyTarget).where(
                    AmazonWeeklyTarget.week_start == date(2026, 9, 14),
                    AmazonWeeklyTarget.model == "TN20",
                ))
            }
        self.assertEqual(sum(value for value in values.values() if value is not None), 30)
        self.assertEqual(len(values), len(AMAZON_SITE_CODES))
        self.assertIsNone(values["美国"])

    def test_sales_actuals_use_campaign_report_money(self):
        series = AMAZON_SERIES[0]
        rows = [
            {"site": "美国", "series": series, "product": "TN10-主链接-黑色", "ad_cost": 300000.0, "clicks": 9000},
            {"site": "美国", "series": series, "product": "TN10-主链接-银色", "ad_cost": 87034.42, "clicks": 3000},
        ]
        result = amazon_sales_apply_campaign_ad_cost(rows, {("美国", series): 54982.14})
        self.assertAlmostEqual(amazon_sales_actuals(result)["ad_cost"], 54982.14)
        self.assertAlmostEqual(amazon_sales_actuals(result)["cpc"], 54982.14 / 12000)
        self.assertTrue(all(row["ad_cost_source"] == "campaign_report" for row in result))

    def test_sales_campaign_money_converts_all_site_native_currency(self):
        async def strategy_payload(*args, **kwargs):
            return {
                "data_quality": {"complete": True, "errors": []},
                "strategies": [
                    {"site": "美国", "series": AMAZON_SERIES[0], "currency": "USD", "metrics": {"ad_cost": 100}},
                    {"site": "德国", "series": AMAZON_SERIES[0], "currency": "EUR", "metrics": {"ad_cost": 100}},
                ],
            }

        async def exchange_rates(*args, **kwargs):
            return {"USD": 1.0, "EUR": 1.15}

        with patch("app.amazon_strategy_board_payload", new=AsyncMock(side_effect=strategy_payload)), \
             patch("app.amazon_usd_exchange_rates", new=AsyncMock(side_effect=exchange_rates)):
            totals, quality = asyncio.run(amazon_sales_campaign_cost_by_series(
                date(2026, 9, 1),
                date(2026, 9, 17),
                ["美国", "德国"],
                {AMAZON_SERIES[0]},
                {},
                [],
                "USD",
                False,
            ))
        self.assertAlmostEqual(totals[("美国", AMAZON_SERIES[0])], 100)
        self.assertAlmostEqual(totals[("德国", AMAZON_SERIES[0])], 115)
        self.assertTrue(quality["complete"])

    def test_sales_campaign_money_fails_closed_when_campaign_spend_is_unclassified(self):
        async def strategy_payload(*args, **kwargs):
            return {
                "data_quality": {
                    "complete": True,
                    "errors": [],
                    "unassigned_campaign_spend": {"德国|EUR": 123.45},
                },
                "strategies": [
                    {"site": "美国", "series": AMAZON_SERIES[0], "currency": "USD", "metrics": {"ad_cost": 100}},
                    {"site": "德国", "series": AMAZON_SERIES[0], "currency": "EUR", "metrics": {"ad_cost": 80}},
                ],
            }

        with patch("app.amazon_strategy_board_payload", new=AsyncMock(side_effect=strategy_payload)):
            with self.assertRaisesRegex(RuntimeError, "已阻止产品表现金额替代"):
                asyncio.run(amazon_sales_campaign_cost_by_series(
                    date(2026, 9, 1), date(2026, 9, 17), ["美国", "德国"],
                    {AMAZON_SERIES[0]}, {}, [], "USD", False,
                ))

    def test_all_site_sales_money_uses_campaign_fx_source(self):
        rows = [{
            "site": "德国", "series": AMAZON_SERIES[0], "currency": "EUR",
            "net_sales": 100, "ad_sales": 20, "ad_cost": 10, "clicks": 5,
        }]

        async def exchange_rates(*args, **kwargs):
            return {"USD": 1.0, "EUR": 1.15}

        with patch("app.amazon_usd_exchange_rates", new=AsyncMock(side_effect=exchange_rates)):
            result = asyncio.run(amazon_convert_sales_money_rows(
                rows, "USD", date(2026, 9, 17)
            ))
        self.assertEqual(result[0]["currency"], "USD")
        self.assertAlmostEqual(result[0]["net_sales"], 115)
        self.assertAlmostEqual(result[0]["ad_sales"], 23)
        self.assertAlmostEqual(result[0]["ad_cost"], 11.5)
        self.assertAlmostEqual(result[0]["cpc"], 2.3)

    def test_fx_prefers_fast_currency_api_and_keeps_usd_base(self):
        captured = {}

        class FakeResponse:
            def raise_for_status(self):
                return None

            def json(self):
                return {"usd": {"eur": 0.8}}

        class FakeClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, params=None, timeout=None):
                captured["url"] = url
                captured["timeout"] = timeout
                return FakeResponse()

        _amazon_cache.pop(
            ("amazon-usd-fx", "2026-09-17", ("EUR",)), None
        )
        with patch("app.httpx.AsyncClient", return_value=FakeClient()):
            rates = asyncio.run(amazon_usd_exchange_rates(
                date(2026, 9, 17), {"USD", "EUR"}
            ))
        self.assertEqual(rates, {"USD": 1.0, "EUR": 1.25})
        self.assertIn("@fawazahmed0/currency-api@2026-09-17", captured["url"])

    def test_fx_falls_back_to_frankfurter_when_currency_api_fails(self):
        captured = {}

        class CurrencyApiResponse:
            def raise_for_status(self):
                raise httpx.HTTPStatusError(
                    "unavailable",
                    request=httpx.Request("GET", "https://currency.test"),
                    response=httpx.Response(503),
                )

        class FrankfurterResponse:
            def raise_for_status(self):
                return None

            def json(self):
                return {"rates": {"EUR": 0.8}}

        class FakeClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, params=None, timeout=None):
                captured["urls"] = captured.get("urls", []) + [url]
                return CurrencyApiResponse() if "fawazahmed0" in url else FrankfurterResponse()

        with patch("app.httpx.AsyncClient", return_value=FakeClient()):
            rates = asyncio.run(amazon_usd_exchange_rates(
                date(2026, 9, 17), {"USD", "EUR"}
            ))
        self.assertEqual(rates, {"USD": 1.0, "EUR": 1.25})
        self.assertTrue(any("api.frankfurter.dev" in url for url in captured["urls"]))

    def test_sales_actuals_reject_mixed_currency_rows(self):
        rows = [
            {"site": "美国", "series": AMAZON_SERIES[0], "currency": "USD", "ad_cost": 10},
            {"site": "德国", "series": AMAZON_SERIES[0], "currency": "EUR", "ad_cost": 10},
        ]
        with self.assertRaisesRegex(RuntimeError, "多币种"):
            amazon_sales_actuals(rows)

    def test_sales_actuals_keep_measured_zero_distinct_from_missing(self):
        actuals = amazon_sales_actuals([{
            "currency": "USD",
            "units": 0,
            "net_sales": 0,
            "clicks": 10,
            "ad_cost": 0,
            "ad_units": 0,
            "ad_orders": 0,
        }])
        self.assertEqual(actuals["units"], 0)
        self.assertEqual(actuals["net_sales"], 0)
        self.assertEqual(actuals["ad_cost"], 0)
        self.assertEqual(actuals["ad_units"], 0)
        self.assertEqual(actuals["cpc"], 0)
        self.assertEqual(actuals["ad_cvr"], 0)
        self.assertIsNone(actuals["ad_sales_share"])

    def test_campaign_cost_zero_and_zero_click_keep_invalid_cpc_missing(self):
        rows = [{
            "site": "美国",
            "series": AMAZON_SERIES[0],
            "clicks": 0,
            "ad_cost": 5,
        }]
        result = amazon_sales_apply_campaign_ad_cost(rows, {
            ("美国", AMAZON_SERIES[0]): 0,
        })
        self.assertEqual(result[0]["ad_cost"], 0)
        self.assertEqual(result[0]["ad_cost_source"], "campaign_report")
        self.assertIsNone(result[0]["cpc"])

    def test_ads_chart_zero_numerator_and_zero_denominator_are_distinct(self):
        rows = amazon_ads_chart_rows({
            "rows": [{
                "period": "2026-09-07~2026-09-13",
                "period_start": "2026-09-07",
                "period_end": "2026-09-13",
                "currency": "USD",
                "net_sales": 0,
                "ad_sales": 0,
                "ad_cost": 0,
                "clicks": 10,
                "ad_orders": 0,
                "sessions": 0,
                "page_views": 0,
            }],
        }, date(2026, 9, 7), date(2026, 9, 7))
        self.assertEqual(rows[0]["ad_cost"], 0)
        self.assertEqual(rows[0]["clicks"], 10)
        self.assertEqual(rows[0]["ad_cvr"], 0)
        self.assertEqual(rows[0]["sessions"], 0)
        self.assertIsNone(rows[0]["fee_ratio"])

    def test_product_performance_mcp_cache_is_not_polluted_by_currency_normalization(self):
        original_cache = dict(_amazon_cache)
        _amazon_cache.clear()
        rows = [{"asin": "B0TEST", "currency_code": "CNY", "net_amount": 10}]

        async def fetch():
            with patch.dict(os.environ, {"LINGXING_MCP_KEY": "test-key"}), \
                 patch("app.fetch_mcp_product_performance", new=AsyncMock(return_value=copy.deepcopy(rows))):
                return await fetch_product_performance(
                    101, date(2026, 9, 1), date(2026, 9, 7), "日", object(),
                    asyncio.Semaphore(1), currency_code="USD",
                )

        try:
            first = asyncio.run(fetch())
            self.assertEqual(first[0]["currency_code"], "USD")
            self.assertEqual(first[0]["net_amount"], 10)
            second = asyncio.run(fetch())
            self.assertEqual(second[0]["currency_code"], "USD")
            self.assertEqual(second[0]["net_amount"], 10)
        finally:
            _amazon_cache.clear()
            _amazon_cache.update(original_cache)

    def test_dashboard_periodic_cache_is_not_polluted_by_endpoint_enrichment(self):
        asin = next(iter(ASIN_MAPPING["US"]))
        product = ASIN_MAPPING["US"][asin]
        series = amazon_series(product)
        performance = [{
            "asin": asin,
            "volume": 1,
            "net_amount": 10,
            "spend": 2,
            "ad_sales_amount": 4,
            "clicks": 10,
        }]
        original_cache = dict(_amazon_cache)
        _amazon_cache.clear()
        try:
            async def fetch():
                async def fake_product_performance(*args):
                    _record_performance_quality(args[8], "mcp", True, None, performance)
                    return performance

                with patch("app.fetch_product_performance", new=fake_product_performance):
                    return await amazon_dashboard_periodic(
                        "日", date(2026, 9, 4), date(2026, 9, 4), "美国",
                        {series}, {product}, {"US": {"sid": 1}},
                    )

            first = asyncio.run(fetch())
            first["rows"][0]["ad_cost"] = 999999
            first["rows"][0]["currency"] = "POLLUTED"
            second = asyncio.run(fetch())
            self.assertEqual(second["rows"][0]["ad_cost"], 2)
            self.assertEqual(second["rows"][0]["currency"], "USD")
            # The cache hit itself must also return a private object. A viewer
            # mutating the second response must not poison the third request.
            second["rows"][0]["ad_cost"] = 888888
            second["rows"][0]["currency"] = "POLLUTED_AGAIN"
            third = asyncio.run(fetch())
            self.assertEqual(third["rows"][0]["ad_cost"], 2)
            self.assertEqual(third["rows"][0]["currency"], "USD")
        finally:
            _amazon_cache.clear()
            _amazon_cache.update(original_cache)

    def test_degraded_product_performance_is_not_cached(self):
        asin = next(iter(ASIN_MAPPING["US"]))
        performance = [{"asin": asin, "volume": 1, "net_amount": 10, "spend": 2}]

        async def fake_product_performance(*args):
            _record_performance_quality(
                args[8],
                "openapi_fallback",
                False,
                "LingXing MCP request failed: 认证请求过于频繁，请稍后重试",
                performance,
            )
            return performance

        before = set(_amazon_cache.keys())
        with patch("app.fetch_product_performance", new=fake_product_performance):
            result = asyncio.run(amazon_dashboard_periodic(
                "日", date(2026, 9, 4), date(2026, 9, 4), "美国",
                set(AMAZON_SERIES), set(AMAZON_PRODUCTS), {"US": {"sid": 1}},
            ))

        self.assertFalse(result["data_quality"]["complete"])
        self.assertEqual(set(_amazon_cache.keys()), before)

    def test_ads_chart_history_is_frozen_until_explicit_refresh(self):
        database = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(database, tables=[AmazonAdsChartWeeklyHistory.__table__])
        history_db = sessionmaker(bind=database, expire_on_commit=False)
        calls: list[date] = []

        async def fake_product_performance(*args):
            calls.append(args[1])
            _record_performance_quality(args[8], "mcp", True, None, [])
            return []

        def call(force_refresh=False, history_cutoff=date(2026, 10, 1)):
            return amazon_dashboard_periodic(
                "周",
                date(2026, 9, 14),
                date(2026, 9, 20),
                "美国",
                set(AMAZON_SERIES),
                set(AMAZON_PRODUCTS),
                {"US": {"sid": 101}},
                force_refresh=force_refresh,
                history_cutoff=history_cutoff,
            )

        with patch("app.fetch_product_performance", new=fake_product_performance), \
             patch("app.session_factory", new=lambda: history_db):
            first = asyncio.run(call())
            with history_db() as db:
                first_fetched_at = db.get(AmazonAdsChartWeeklyHistory, 1).fetched_at

            # Force the range-level cache to expire. The second ordinary open
            # must still avoid LingXing because the historical week is frozen.
            _amazon_cache.clear()
            second = asyncio.run(call())

            refreshed = asyncio.run(call(force_refresh=True))
            with history_db() as db:
                stored = db.get(AmazonAdsChartWeeklyHistory, 1)

        self.assertTrue(first["data_quality"]["complete"])
        self.assertEqual(second["rows"], first["rows"])
        self.assertTrue(refreshed["data_quality"]["complete"])
        self.assertEqual([item.day for item in calls], [14, 14])
        self.assertIsNotNone(stored)
        self.assertEqual(stored.row_count, 0)
        self.assertGreaterEqual(stored.fetched_at, first_fetched_at)

    def test_periodic_fetch_reuses_raw_payload_across_series_filters(self):
        asin = next(iter(ASIN_MAPPING["US"]))
        product = ASIN_MAPPING["US"][asin]
        series = amazon_series(product)
        # A fully typed row: only complete SP/SB/SBV/SD payloads are cached.
        performance = [{
            "asin": asin, "volume": 1, "net_amount": 10, "spend": 2, "ad_sales_amount": 4, "clicks": 4226,
            "ad_impressions_sp": 100, "shared_ad_impressions_sb": 20, "shared_ad_impressions_sbv": 10, "ad_impressions_sd": 5,
            "ad_clicks_sp": 3239, "ad_clicks_sb": 417, "ad_clicks_sbv": 100, "ad_clicks_sd": 470,
            "ads_sp_sales_volume_quantity": 30, "shared_ads_sb_sales_volume_quantity": 4,
            "shared_ads_sbv_sales_volume_quantity": 1, "ads_sd_sales_volume_quantity": 2,
            "ad_order_quantity_sp": 29, "shared_ad_order_quantity_sb": 4,
            "shared_ad_order_quantity_sbv": 1, "ad_order_quantity_sd": 2,
        }]
        calls: list[tuple[Any, ...]] = []
        original_cache = dict(_amazon_cache)
        _amazon_cache.clear()
        try:
            async def fake_product_performance(*args):
                calls.append((args[0], args[1], args[2]))
                _record_performance_quality(args[8], "mcp", True, None, performance)
                return performance

            async def run(selected_series):
                with patch("app.fetch_product_performance", new=fake_product_performance):
                    return await amazon_dashboard_periodic(
                        "日", date(2026, 9, 4), date(2026, 9, 4), "美国",
                        selected_series, {product}, {"US": {"sid": 1}},
                    )

            first = asyncio.run(run({series}))
            second = asyncio.run(run(set(AMAZON_SERIES)))
            third = asyncio.run(run({series}))
        finally:
            _amazon_cache.clear()
            _amazon_cache.update(original_cache)

        # The series filter only changes frontend grouping, so the identical
        # store-period payload must not be fetched from LingXing again.
        self.assertEqual(calls, [(1, date(2026, 9, 4), date(2026, 9, 4))])
        self.assertEqual(second["rows"][0]["ad_cost"], first["rows"][0]["ad_cost"])
        self.assertEqual(third["rows"][0]["ad_cost"], first["rows"][0]["ad_cost"])
        self.assertTrue(second["data_quality"]["complete"])

    def test_completed_periods_are_frozen_for_every_comparison_mode(self):
        database = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(database, tables=[AmazonAdsChartWeeklyHistory.__table__])
        history_db = sessionmaker(bind=database, expire_on_commit=False)
        calls: list[tuple[date, date]] = []

        async def fake_product_performance(*args):
            calls.append((args[1], args[2]))
            _record_performance_quality(args[8], "mcp", True, None, [])
            return []

        def call(comparison, start, end, force_refresh=False):
            return amazon_dashboard_periodic(
                comparison, start, end, "美国",
                set(AMAZON_SERIES), set(AMAZON_PRODUCTS), {"US": {"sid": 101}},
                force_refresh=force_refresh,
                history_cutoff=date(2026, 10, 1),
            )

        original_cache = dict(_amazon_cache)
        _amazon_cache.clear()
        try:
            with patch("app.fetch_product_performance", new=fake_product_performance), \
                 patch("app.session_factory", new=lambda: history_db):
                asyncio.run(call("日", date(2026, 9, 4), date(2026, 9, 5)))
                _amazon_cache.clear()
                asyncio.run(call("自定义", date(2026, 9, 4), date(2026, 9, 5)))
                _amazon_cache.clear()
                frozen = asyncio.run(call("日", date(2026, 9, 4), date(2026, 9, 5)))
                asyncio.run(call("日", date(2026, 9, 4), date(2026, 9, 5), force_refresh=True))
        finally:
            _amazon_cache.clear()
            _amazon_cache.update(original_cache)

        self.assertTrue(frozen["data_quality"]["complete"])
        # Two frozen days, one frozen custom range, then the daily view reads
        # its frozen days without LingXing until an explicit refresh.
        self.assertEqual(calls, [
            (date(2026, 9, 4), date(2026, 9, 4)),
            (date(2026, 9, 5), date(2026, 9, 5)),
            (date(2026, 9, 4), date(2026, 9, 5)),
            (date(2026, 9, 4), date(2026, 9, 4)),
            (date(2026, 9, 5), date(2026, 9, 5)),
        ])
        with history_db() as db:
            self.assertEqual(db.query(AmazonAdsChartWeeklyHistory).count(), 3)

    def test_cached_payloads_skip_the_typed_matrix_rescan(self):
        asin = next(iter(ASIN_MAPPING["US"]))
        product = ASIN_MAPPING["US"][asin]
        performance = [{
            "asin": asin, "volume": 1, "net_amount": 10, "spend": 2, "ad_sales_amount": 4, "clicks": 4226,
            "ad_impressions_sp": 100, "shared_ad_impressions_sb": 20, "shared_ad_impressions_sbv": 10, "ad_impressions_sd": 5,
            "ad_clicks_sp": 3239, "ad_clicks_sb": 417, "ad_clicks_sbv": 100, "ad_clicks_sd": 470,
            "ads_sp_sales_volume_quantity": 30, "shared_ads_sb_sales_volume_quantity": 4,
            "shared_ads_sbv_sales_volume_quantity": 1, "ads_sd_sales_volume_quantity": 2,
            "ad_order_quantity_sp": 29, "shared_ad_order_quantity_sb": 4,
            "shared_ad_order_quantity_sbv": 1, "ad_order_quantity_sd": 2,
        }]
        database = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(database, tables=[AmazonAdsChartWeeklyHistory.__table__])
        history_db = sessionmaker(bind=database, expire_on_commit=False)
        scans: list[int] = []
        real_scan = app_module.product_performance_typed_metrics_present

        def counting_scan(row):
            scans.append(1)
            return real_scan(row)

        async def fake_product_performance(*args):
            _record_performance_quality(args[8], "mcp", True, None, performance)
            return performance

        def run(series):
            with patch("app.fetch_product_performance", new=fake_product_performance), \
                 patch("app.product_performance_typed_metrics_present", new=counting_scan), \
                 patch("app.session_factory", new=lambda: history_db):
                return asyncio.run(amazon_dashboard_periodic(
                    "日", date(2026, 9, 4), date(2026, 9, 4), "美国",
                    {series}, {product}, {"US": {"sid": 101}},
                    history_cutoff=date(2026, 10, 1),
                ))

        series_a = "TN10系列（主链接）汇总"
        series_b = "TN20系列（主链接）汇总"
        series_c = "TN10系列（小链接）汇总"
        original_cache = dict(_amazon_cache)
        _amazon_cache.clear()
        app_module._amazon_history_row_counts.clear()
        try:
            run(series_a)  # upstream fetch + freeze: the matrix is scanned
            self.assertGreater(len(scans), 0)
            scans.clear()
            run(series_b)  # frozen payload with memoized counts: no rescan
            self.assertEqual(scans, [])
            _amazon_cache.clear()
            run(series_c)  # frozen payload again: no rescan
            self.assertEqual(scans, [])
            # After a process restart the first frozen read scans once, then
            # the counts are memoized again.
            app_module._amazon_history_row_counts.clear()
            run(series_b)
            self.assertGreater(len(scans), 0)
            scans.clear()
            run(series_a)
            self.assertEqual(scans, [])
        finally:
            _amazon_cache.clear()
            _amazon_cache.update(original_cache)
            app_module._amazon_history_row_counts.clear()

    def test_history_store_keeps_payloads_larger_than_mysql_text(self):
        database = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(database, tables=[AmazonAdsChartWeeklyHistory.__table__])
        history_db = sessionmaker(bind=database, expire_on_commit=False)
        big_rows = [{"asin": f"B0BIG{index}", "volume": 1, "note": "x" * 2000} for index in range(40)]

        with patch("app.session_factory", new=lambda: history_db):
            # Outside MySQL the widening step is a no-op and must not raise.
            app_module.widen_amazon_history_payload(database)
            written = app_module.amazon_ads_chart_history_write(
                "big-payload",
                site_code="US",
                sid=101,
                week_start=date(2026, 9, 1),
                week_end=date(2026, 9, 1),
                currency="USD",
                rows=big_rows,
            )
            found = app_module.amazon_ads_chart_history_read_many(["big-payload"])

        self.assertGreater(len(json.dumps(big_rows)), 65535)
        self.assertTrue(written)
        self.assertEqual(found["big-payload"], big_rows)

    def test_history_batch_read_loads_all_frozen_periods_with_one_query(self):
        from sqlalchemy import event

        database = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(database, tables=[AmazonAdsChartWeeklyHistory.__table__])
        history_db = sessionmaker(bind=database, expire_on_commit=False)
        statements: list[str] = []
        event.listen(
            database,
            "before_cursor_execute",
            lambda conn, cursor, statement, parameters, context, executemany: statements.append(statement),
        )
        rows = [{"asin": "B0TEST", "volume": 1}]

        with patch("app.session_factory", new=lambda: history_db):
            for index, day in enumerate((date(2026, 9, 1), date(2026, 9, 2), date(2026, 9, 3))):
                app_module.amazon_ads_chart_history_write(
                    f"key-{index}",
                    site_code="US",
                    sid=101,
                    week_start=day,
                    week_end=day,
                    currency="USD",
                    rows=rows,
                )
            statements.clear()
            found = app_module.amazon_ads_chart_history_read_many(
                ["key-0", "key-2", "missing-key"]
            )

        self.assertEqual(set(found), {"key-0", "key-2"})
        self.assertEqual(found["key-0"], rows)
        self.assertEqual(
            len([statement for statement in statements if statement.lstrip().upper().startswith("SELECT")]),
            1,
        )

    def test_dashboard_route_freezes_completed_periods_like_the_ads_chart(self):
        periodic = AsyncMock(return_value={"rows": [], "data_quality": {}})
        environment = {
            "LINGXING_MCP_KEY": "test-mcp-key",
            "LINGXING_SIDS_JSON": json.dumps({"美国": {"sid": 101}}, ensure_ascii=False),
        }
        with patch.dict(os.environ, environment), \
             patch("app.amazon_data_source_mapping_snapshot", new=dict), \
             patch("app.amazon_dashboard_periodic", new=periodic), TestClient(
                 app_module.app, raise_server_exceptions=False,
             ) as client:
            response = client.get(
                "/api/amazon/dashboard"
                "?comparison=%E5%91%A8&start_date=2026-09-14&end_date=2026-09-20&site=%E7%BE%8E%E5%9B%BD"
            )

        self.assertEqual(response.status_code, 200)
        cutoff = periodic.call_args.kwargs["history_cutoff"]
        self.assertIsInstance(cutoff, date)
        self.assertLessEqual(cutoff, date.today() - timedelta(days=app_module.AMAZON_HISTORY_FREEZE_DAYS))

    def test_ads_chart_recent_weeks_and_other_calls_do_not_write_history(self):
        database = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(database, tables=[AmazonAdsChartWeeklyHistory.__table__])
        history_db = sessionmaker(bind=database, expire_on_commit=False)

        async def fake_product_performance(*args):
            _record_performance_quality(args[8], "mcp", True, None, [])
            return []

        with patch("app.fetch_product_performance", new=fake_product_performance), \
             patch("app.session_factory", new=lambda: history_db):
            asyncio.run(amazon_dashboard_periodic(
                "周", date(2026, 9, 14), date(2026, 9, 20), "美国",
                set(AMAZON_SERIES), set(AMAZON_PRODUCTS), {"US": {"sid": 101}},
                history_cutoff=date(2026, 10, 1),
            ))
            _amazon_cache.clear()
            recent = asyncio.run(amazon_dashboard_periodic(
                "周", date(2026, 10, 5), date(2026, 10, 11), "美国",
                set(AMAZON_SERIES), set(AMAZON_PRODUCTS), {"US": {"sid": 101}},
                history_cutoff=date(2026, 10, 1),
            ))
            _amazon_cache.clear()
            other_dashboard = asyncio.run(amazon_dashboard_periodic(
                "周", date(2026, 9, 14), date(2026, 9, 20), "美国",
                set(AMAZON_SERIES), set(AMAZON_PRODUCTS), {"US": {"sid": 101}},
            ))

        self.assertTrue(recent["data_quality"]["complete"])
        self.assertTrue(other_dashboard["data_quality"]["complete"])
        with history_db() as db:
            self.assertEqual(db.query(AmazonAdsChartWeeklyHistory).count(), 1)

    def test_ads_chart_does_not_freeze_degraded_history(self):
        database = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(database, tables=[AmazonAdsChartWeeklyHistory.__table__])
        history_db = sessionmaker(bind=database, expire_on_commit=False)
        asin = next(iter(ASIN_MAPPING["US"]))

        async def degraded_product_performance(*args):
            _record_performance_quality(
                args[8], "openapi_fallback", False, "mcp rate limited", [{"asin": asin}]
            )
            return [{"asin": asin, "volume": 1}]

        with patch("app.fetch_product_performance", new=degraded_product_performance), \
             patch("app.session_factory", new=lambda: history_db):
            result = asyncio.run(amazon_dashboard_periodic(
                "周", date(2026, 9, 14), date(2026, 9, 20), "美国",
                set(AMAZON_SERIES), set(AMAZON_PRODUCTS), {"US": {"sid": 101}},
                history_cutoff=date(2026, 10, 1),
            ))

        self.assertFalse(result["data_quality"]["complete"])
        with history_db() as db:
            self.assertEqual(db.query(AmazonAdsChartWeeklyHistory).count(), 0)

    def test_ads_chart_history_key_changes_with_mapping_and_filter(self):
        base = {
            "site_code": "US",
            "sid": 101,
            "week_start": date(2026, 9, 14),
            "week_end": date(2026, 9, 20),
            "asin_filter": ["B000B", "B000A"],
            "currency": "USD",
            "mapping_fingerprint": (("US", "B000A", "p1"),),
        }
        original = amazon_ads_chart_history_cache_key(**base)
        changed_asins = amazon_ads_chart_history_cache_key(**{**base, "asin_filter": ["B000C"]})
        changed_mapping = amazon_ads_chart_history_cache_key(**{
            **base,
            "mapping_fingerprint": (("US", "B000A", "p2"),),
        })
        self.assertNotEqual(original, changed_asins)
        self.assertNotEqual(original, changed_mapping)

    def test_ads_charts_future_weeks_return_empty_without_upstream_request(self):
        env = {
            "LINGXING_MCP_KEY": "test-key",
            "LINGXING_SIDS_JSON": json.dumps({"US": {"sid": 101}}),
        }
        periodic_mock = AsyncMock()
        with patch.dict(os.environ, env), \
             patch("app.lingxing_store_rows", new=AsyncMock(return_value=[])), \
             patch("app.amazon_data_source_mapping_snapshot", return_value=ASIN_MAPPING), \
             patch("app.amazon_dashboard_periodic", new=periodic_mock):
            result = asyncio.run(amazon_ads_charts(
                date(2099, 1, 4),
                date(2099, 1, 4),
                "美国",
                "TN10",
                False,
            ))
        periodic_mock.assert_not_called()
        self.assertEqual(len(result["rows"]), 1)
        self.assertTrue(result["data_quality"]["complete"])
        for key in ("net_sales", "ad_sales", "ad_cost", "clicks", "sessions", "page_views"):
            self.assertIsNone(result["rows"][0][key])

    def test_ads_charts_large_request_returns_immediately_and_polls_job_result(self):
        periodic = {
            "data_quality": {"source": "mcp", "complete": True, "errors": []},
            "rows": [{
                "period": "2026-09-07~2026-09-13",
                "period_start": "2026-09-07",
                "period_end": "2026-09-13",
                "currency": "USD",
                "net_sales": 100,
                "ad_sales": 25,
                "ad_cost": 5,
                "clicks": 20,
                "ad_orders": 1,
                "sessions": 30,
                "page_views": 40,
            }],
        }
        env = {
            "LINGXING_MCP_KEY": "test-key",
            "LINGXING_SIDS_JSON": json.dumps({
                site_code: {"sid": 101} for site_code in AMAZON_SITE_CODES
            }),
        }
        periodic_mock = AsyncMock(return_value=periodic)

        async def scenario():
            with patch.dict(os.environ, env), \
                 patch("app.lingxing_store_rows", new=AsyncMock(return_value=[])), \
                 patch("app.amazon_data_source_mapping_snapshot", return_value=ASIN_MAPPING), \
                 patch("app.amazon_dashboard_periodic", new=periodic_mock):
                first = await amazon_ads_charts(
                    date(2026, 9, 7),
                    date(2026, 10, 5),
                    "全部站点",
                    "TN10",
                    False,
                )
                state = next(iter(_amazon_ads_chart_jobs.values()))
                await state["task"]
                second = await amazon_ads_charts(
                    date(2026, 9, 7),
                    date(2026, 10, 5),
                    "全部站点",
                    "TN10",
                    False,
                )
            return first, second

        first, second = asyncio.run(scenario())
        self.assertEqual(first["fetch_status"], "preparing")
        self.assertTrue(first["data_quality"]["notice"])
        self.assertEqual(periodic_mock.await_count, 1)
        self.assertEqual(second["fetch_status"], "ready")
        self.assertEqual(second["rows"][0]["net_sales"], 100)

    def test_sales_dashboard_background_job_preserves_legacy_client_protocol(self):
        class FakeSession:
            def scalars(self, _query):
                return iter([])

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        async def payload(*_args, **_kwargs):
            callback = _kwargs.get("progress_callback") or (
                _args[-1] if _args and callable(_args[-1]) else None
            )
            if callback:
                callback({"stage": "product_performance", "message": "正在抓取领星产品表现数据"})
            return {
                "dimension": "month",
                "rows": [{"metric": "销量", "value": 12}],
                "targets": {},
                "data_quality": {"source": "mcp", "complete": True, "errors": []},
            }

        payload_mock = AsyncMock(side_effect=payload)

        async def scenario():
            with patch.object(app_module, "session_factory", new=lambda: lambda: FakeSession()), \
                    patch("app.amazon_data_source_mapping_snapshot", return_value=ASIN_MAPPING), \
                    patch("app._amazon_sales_monthly_dashboard_payload", new=payload_mock):
                first = await app_module.amazon_sales_dashboard(
                    year=2026,
                    month=9,
                    model="TN10",
                    site="美国",
                    refresh=False,
                    include_comparison=False,
                    client="sales-background.v1",
                    x_sync_key=None,
                )
                state = next(iter(_amazon_sales_dashboard_jobs.values()))
                await state["task"]
                second = await app_module.amazon_sales_dashboard(
                    year=2026,
                    month=9,
                    model="TN10",
                    site="美国",
                    refresh=False,
                    include_comparison=False,
                    client="sales-background.v1",
                    x_sync_key=None,
                )
                app_module._invalidate_amazon_sales_dashboard_jobs()
                legacy = await app_module.amazon_sales_dashboard(
                    year=2026,
                    month=9,
                    model="TN10",
                    site="美国",
                    refresh=False,
                    include_comparison=False,
                    client="legacy",
                    x_sync_key=None,
                )
            return first, second, legacy

        first, second, legacy = asyncio.run(scenario())
        self.assertEqual(first["fetch_status"], "preparing")
        self.assertEqual(second["fetch_status"], "ready")
        self.assertIn("正在抓取领星产品表现数据", second["fetch_progress"]["message"])
        self.assertEqual(second["rows"][0]["value"], 12)
        second["rows"][0]["value"] = 999
        self.assertEqual(payload_mock.await_count, 2)
        self.assertEqual(legacy["rows"][0]["value"], 12)
        self.assertNotIn("fetch_status", legacy)

    def test_sales_dashboard_background_error_is_surfaced_on_next_poll(self):
        class FakeSession:
            def scalars(self, _query):
                return iter([])

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        async def failing_payload(*_args, **_kwargs):
            callback = _kwargs.get("progress_callback")
            if callback:
                callback({"stage": "campaign_report", "message": "正在汇总完整广告活动"})
            raise app_module.HTTPException(status_code=502, detail="领星产品表现数据获取失败")

        async def scenario():
            with patch.object(app_module, "session_factory", new=lambda: lambda: FakeSession()), \
                    patch("app.amazon_data_source_mapping_snapshot", return_value=ASIN_MAPPING), \
                    patch("app._amazon_sales_monthly_dashboard_payload", new=AsyncMock(side_effect=failing_payload)):
                await app_module.amazon_sales_dashboard(
                    year=2026,
                    month=9,
                    model="TN10",
                    site="美国",
                    refresh=False,
                    include_comparison=False,
                    client="sales-background.v1",
                    x_sync_key=None,
                )
                state = next(iter(_amazon_sales_dashboard_jobs.values()))
                await state["task"]
                await app_module.amazon_sales_dashboard(
                    year=2026,
                    month=9,
                    model="TN10",
                    site="美国",
                    refresh=False,
                    include_comparison=False,
                    client="sales-background.v1",
                    x_sync_key=None,
                )

        with self.assertRaisesRegex(app_module.HTTPException, "领星产品表现数据获取失败"):
            asyncio.run(scenario())

    def test_sales_dashboard_refresh_poll_returns_result_without_restart(self):
        class FakeSession:
            def scalars(self, _query):
                return iter([])

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        payload_mock = AsyncMock(return_value={
            "dimension": "month",
            "rows": [{"metric": "销量", "value": 12}],
            "targets": {},
            "data_quality": {"source": "mcp", "complete": True, "errors": []},
        })

        async def scenario():
            with patch.object(app_module, "session_factory", new=lambda: lambda: FakeSession()), \
                    patch("app.amazon_data_source_mapping_snapshot", return_value=ASIN_MAPPING), \
                    patch("app._amazon_sales_monthly_dashboard_payload", new=payload_mock):
                first = await app_module.amazon_sales_dashboard(
                    year=2026,
                    month=9,
                    model="TN10",
                    site="美国",
                    refresh=True,
                    include_comparison=False,
                    client="sales-background.v1",
                    poll=False,
                    x_sync_key=None,
                )
                state = next(iter(_amazon_sales_dashboard_jobs.values()))
                await state["task"]
                polled = await app_module.amazon_sales_dashboard(
                    year=2026,
                    month=9,
                    model="TN10",
                    site="美国",
                    refresh=True,
                    include_comparison=False,
                    client="sales-background.v1",
                    poll=True,
                    x_sync_key=None,
                )
                legacy_poll = await app_module.amazon_sales_dashboard(
                    year=2026,
                    month=9,
                    model="TN10",
                    site="美国",
                    refresh=True,
                    include_comparison=False,
                    client="sales-background.v1",
                    poll=None,
                    x_sync_key=None,
                )
            return first, polled, legacy_poll

        first, polled, legacy_poll = asyncio.run(scenario())
        self.assertEqual(first["fetch_status"], "refreshing")
        self.assertEqual(polled["fetch_status"], "ready")
        self.assertEqual(legacy_poll["fetch_status"], "ready")
        self.assertEqual(polled["rows"][0]["value"], 12)
        self.assertEqual(payload_mock.await_count, 1)

    def test_sales_weekly_dashboard_refresh_poll_returns_result_without_restart(self):
        class FakeSession:
            def scalars(self, _query):
                return iter([])

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        payload_mock = AsyncMock(return_value={
            "dimension": "week",
            "rows": [{"metric": "销量", "value": 8}],
            "targets": {},
            "data_quality": {"source": "mcp", "complete": True, "errors": []},
        })

        async def scenario():
            with patch.object(app_module, "session_factory", new=lambda: lambda: FakeSession()), \
                    patch("app.amazon_data_source_mapping_snapshot", return_value=ASIN_MAPPING), \
                    patch("app._amazon_sales_weekly_dashboard_payload", new=payload_mock):
                first = await app_module.amazon_sales_weekly_dashboard(
                    week_start=date(2026, 9, 7),
                    model="TN10",
                    site="美国",
                    refresh=True,
                    include_comparison=False,
                    client="sales-background.v1",
                    poll=False,
                    x_sync_key=None,
                )
                state = next(iter(_amazon_sales_dashboard_jobs.values()))
                await state["task"]
                polled = await app_module.amazon_sales_weekly_dashboard(
                    week_start=date(2026, 9, 7),
                    model="TN10",
                    site="美国",
                    refresh=True,
                    include_comparison=False,
                    client="sales-background.v1",
                    poll=True,
                    x_sync_key=None,
                )
            return first, polled

        first, polled = asyncio.run(scenario())
        self.assertEqual(first["fetch_status"], "refreshing")
        self.assertEqual(polled["fetch_status"], "ready")
        self.assertEqual(polled["rows"][0]["value"], 8)
        self.assertEqual(payload_mock.await_count, 1)

    def test_sales_dashboard_refresh_failure_poll_does_not_restart_job(self):
        class FakeSession:
            def scalars(self, _query):
                return iter([])

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        payload_mock = AsyncMock(side_effect=app_module.HTTPException(
            status_code=502,
            detail="领星产品表现数据获取失败（ReadTimeout）",
        ))

        async def scenario():
            with patch.object(app_module, "session_factory", new=lambda: lambda: FakeSession()), \
                    patch("app.amazon_data_source_mapping_snapshot", return_value=ASIN_MAPPING), \
                    patch("app._amazon_sales_monthly_dashboard_payload", new=payload_mock):
                await app_module.amazon_sales_dashboard(
                    year=2026,
                    month=9,
                    model="TN10",
                    site="美国",
                    refresh=True,
                    include_comparison=False,
                    client="sales-background.v1",
                    poll=False,
                    x_sync_key=None,
                )
                state = next(iter(_amazon_sales_dashboard_jobs.values()))
                await state["task"]
                await app_module.amazon_sales_dashboard(
                    year=2026,
                    month=9,
                    model="TN10",
                    site="美国",
                    refresh=True,
                    include_comparison=False,
                    client="sales-background.v1",
                    poll=True,
                    x_sync_key=None,
                )

        with self.assertRaisesRegex(app_module.HTTPException, "ReadTimeout"):
            asyncio.run(scenario())
        self.assertEqual(payload_mock.await_count, 1)

    def test_sales_weekly_dashboard_refresh_failure_poll_does_not_restart_job(self):
        class FakeSession:
            def scalars(self, _query):
                return iter([])

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        payload_mock = AsyncMock(side_effect=app_module.HTTPException(
            status_code=502,
            detail="领星产品表现数据获取失败（ReadTimeout）",
        ))

        async def scenario():
            with patch.object(app_module, "session_factory", new=lambda: lambda: FakeSession()), \
                    patch("app.amazon_data_source_mapping_snapshot", return_value=ASIN_MAPPING), \
                    patch("app._amazon_sales_weekly_dashboard_payload", new=payload_mock):
                await app_module.amazon_sales_weekly_dashboard(
                    week_start=date(2026, 9, 7),
                    model="TN10",
                    site="美国",
                    refresh=True,
                    include_comparison=False,
                    client="sales-background.v1",
                    poll=False,
                    x_sync_key=None,
                )
                state = next(iter(_amazon_sales_dashboard_jobs.values()))
                await state["task"]
                await app_module.amazon_sales_weekly_dashboard(
                    week_start=date(2026, 9, 7),
                    model="TN10",
                    site="美国",
                    refresh=True,
                    include_comparison=False,
                    client="sales-background.v1",
                    poll=True,
                    x_sync_key=None,
                )

        with self.assertRaisesRegex(app_module.HTTPException, "ReadTimeout"):
            asyncio.run(scenario())
        self.assertEqual(payload_mock.await_count, 1)

    def test_ads_charts_refresh_failure_surfaces_error_without_stale_data(self):
        periodic_mock = AsyncMock(side_effect=RuntimeError("认证请求过于频繁"))
        env = {
            "LINGXING_MCP_KEY": "test-key",
            "LINGXING_SIDS_JSON": json.dumps({
                site_code: {"sid": 101} for site_code in AMAZON_SITE_CODES
            }),
        }
        old_payload = {
            "data_quality": {"source": "mcp", "complete": True, "errors": []},
            "rows": [{
                "period_start": "2026-09-07",
                "period_end": "2026-09-13",
                "currency": "USD",
                "net_sales": 88,
            }],
        }

        async def scenario():
            with patch.dict(os.environ, env), \
                 patch("app.lingxing_store_rows", new=AsyncMock(return_value=[])), \
                 patch("app.amazon_data_source_mapping_snapshot", return_value=ASIN_MAPPING), \
                patch("app.amazon_dashboard_periodic", new=periodic_mock):
                await amazon_ads_charts(
                    date(2026, 9, 7), date(2026, 9, 7), "全部站点", "TN10", False,
                )
                job_key = next(iter(_amazon_ads_chart_jobs))
                preparing_state = _amazon_ads_chart_jobs.pop(job_key)
                preparing_state["task"].cancel()
                await asyncio.gather(preparing_state["task"], return_exceptions=True)
                _amazon_cache[job_key[1:]] = (time.monotonic() - 999999, old_payload)
                result = await amazon_ads_charts(
                    date(2026, 9, 7), date(2026, 9, 7), "全部站点", "TN10", True,
                )
                state = next(iter(_amazon_ads_chart_jobs.values()))
                await state["task"]
                with self.assertRaisesRegex(app_module.HTTPException, "领星产品表现数据获取失败"):
                    await amazon_ads_charts(
                        date(2026, 9, 7), date(2026, 9, 7), "全部站点", "TN10", False,
                    )
            return result, job_key

        result, job_key = asyncio.run(scenario())
        self.assertEqual(result["fetch_status"], "preparing")
        self.assertEqual(len(result["rows"]), 1)
        self.assertIsNone(result["rows"][0]["net_sales"])
        self.assertIn("后台执行", result["data_quality"]["notice"])
        with patch.dict(os.environ, env), \
             patch("app.lingxing_store_rows", new=AsyncMock(return_value=[])), \
             patch("app.amazon_data_source_mapping_snapshot", return_value=ASIN_MAPPING):
            with self.assertRaisesRegex(app_module.HTTPException, "领星产品表现数据获取失败"):
                asyncio.run(amazon_ads_charts(
                    date(2026, 9, 7), date(2026, 9, 7), "全部站点", "TN10", False,
                ))
        self.assertNotIn(job_key[1:], _amazon_cache)

    def test_sales_money_reconciliation_fails_on_material_source_gap(self):
        rows = [{"site": "美国", "series": AMAZON_SERIES[0], "currency": "USD", "ad_cost": 387034.42}]
        with self.assertRaisesRegex(RuntimeError, "交叉校验失败"):
            amazon_sales_validate_money_reconciliation(
                rows, {("美国", AMAZON_SERIES[0]): 54982.14}
            )

    def test_sales_money_reconciliation_merges_primary_and_small_campaign_series(self):
        rows = [
            {"site": "美国", "series": AMAZON_SERIES[0], "currency": "USD", "ad_cost": 42358.18},
            {"site": "美国", "series": AMAZON_SERIES[1], "currency": "USD", "ad_cost": 8116.02},
        ]
        reconciliation = amazon_sales_validate_money_reconciliation(rows, {
            ("美国", AMAZON_SERIES[0]): 50014.96,
            ("美国", AMAZON_SERIES[1]): 5131.82,
        })
        self.assertTrue(reconciliation["complete"])
        self.assertEqual(len(reconciliation["checks"]), 1)
        self.assertEqual(reconciliation["checks"][0]["model"], "TN10")
        self.assertAlmostEqual(reconciliation["checks"][0]["campaign_report"], 55146.78)
        self.assertAlmostEqual(reconciliation["checks"][0]["product_performance"], 50474.20)
        self.assertTrue(reconciliation["checks"][0]["passed"])

    def test_sales_money_reconciliation_allows_short_week_attribution_drift(self):
        rows = [
            {"site": "美国", "series": AMAZON_SERIES[0], "currency": "USD", "ad_cost": 7459.41},
            {"site": "美国", "series": AMAZON_SERIES[1], "currency": "USD", "ad_cost": 1543.07},
        ]
        reconciliation = amazon_sales_validate_money_reconciliation(rows, {
            ("美国", AMAZON_SERIES[0]): 9014.72,
            ("美国", AMAZON_SERIES[1]): 1087.81,
        })
        check = reconciliation["checks"][0]
        self.assertEqual(check["status"], "warning")
        self.assertTrue(check["passed"])
        self.assertEqual(len(reconciliation["warnings"]), 1)

    def test_sales_actual_rows_replace_product_performance_money(self):
        series = AMAZON_SERIES[0]
        periodic = {
            "rows": [{
                "site": "美国", "series": series, "product": "TN10-主链接-黑色",
                "units": 100, "net_sales": 20000, "clicks": 12000,
                "ad_cost": 54982.14, "ad_units": 300, "ad_orders": 240,
            }],
            "data_quality": {"source": "mcp", "complete": True, "errors": []},
        }

        async def strategy_payload(*args, **kwargs):
            return {
                "data_quality": {"complete": True, "errors": []},
                "strategies": [{
                    "site": "美国", "series": series, "currency": "USD",
                    "metrics": {"ad_cost": 54982.14},
                }],
            }

        env = {
            "LINGXING_MCP_KEY": "test-key",
            "LINGXING_SIDS_JSON": json.dumps({"US": {"sid": 101}}),
        }
        with patch.dict(os.environ, env), \
             patch("app.lingxing_store_rows", new=AsyncMock(return_value=[])), \
             patch("app.amazon_dashboard_periodic", new=AsyncMock(return_value=periodic)), \
             patch("app.amazon_strategy_board_payload", new=AsyncMock(side_effect=strategy_payload)):
            rows, quality = asyncio.run(amazon_sales_actual_rows(
                date(2026, 9, 1), date(2026, 9, 17), "月", ["美国"],
                {series}, {"TN10-主链接-黑色"}, False,
            ))
        actuals = amazon_sales_actuals(rows)
        self.assertAlmostEqual(actuals["ad_cost"], 54982.14)
        self.assertAlmostEqual(actuals["cpc"], 54982.14 / 12000)
        self.assertEqual(actuals["units"], 100)
        self.assertEqual(actuals["clicks"], 12000)
        self.assertEqual(quality["ad_money_source"], "campaign_report")

    def test_sales_campaign_money_fails_closed_when_inventory_incomplete(self):
        async def strategy_payload(*args, **kwargs):
            return {"data_quality": {"complete": False, "errors": ["missing SB"]}, "strategies": []}

        with patch("app.amazon_strategy_board_payload", new=AsyncMock(side_effect=strategy_payload)):
            with self.assertRaisesRegex(RuntimeError, "广告活动金额来源不完整"):
                asyncio.run(amazon_sales_campaign_cost_by_series(
                    date(2026, 9, 1), date(2026, 9, 17), ["美国"],
                    {AMAZON_SERIES[0]}, {}, [], "original", False,
                ))

    def test_monthly_target_migration_adds_site_without_losing_legacy_rows(self):
        database = create_engine("sqlite:///:memory:")
        with database.begin() as connection:
            connection.execute(text("""
                CREATE TABLE amazon_monthly_targets (
                    id INTEGER PRIMARY KEY,
                    year INTEGER NOT NULL,
                    month INTEGER NOT NULL,
                    model VARCHAR(16) NOT NULL,
                    target_units NUMERIC(18, 4),
                    UNIQUE (year, month, model)
                )
            """))
            connection.execute(text(
                "INSERT INTO amazon_monthly_targets (year, month, model, target_units) VALUES (2026, 9, 'TN10', 100)"
            ))

        migrate_amazon_monthly_targets(database)

        inspector = inspect(database)
        columns = {column["name"] for column in inspector.get_columns(AmazonMonthlyTarget.__tablename__)}
        indexes = inspector.get_indexes(AmazonMonthlyTarget.__tablename__)
        with database.connect() as connection:
            row = connection.execute(text(
                "SELECT year, month, model, site, target_units FROM amazon_monthly_targets"
            )).one()
        self.assertIn("site", columns)
        self.assertIn("target_aov", columns)
        self.assertEqual(row.site, AMAZON_SALES_ALL_SITES)
        self.assertEqual(row.target_units, 100)
        self.assertTrue(any(index["name"] == "uq_amazon_monthly_target_scope_site" and index["unique"] for index in indexes))
        self.assertFalse(any(index["unique"] and set(index["column_names"] or []) == {"year", "month", "model"} for index in indexes))

    def test_monthly_targets_can_store_the_same_scope_for_different_sites(self):
        database = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(database, tables=[AmazonMonthlyTarget.__table__])
        migrate_amazon_monthly_targets(database)
        from sqlalchemy.orm import Session
        with Session(database) as db:
            timestamp = datetime(2026, 9, 17, tzinfo=timezone.utc)
            db.add_all([
                AmazonMonthlyTarget(year=2026, month=9, model="TN10", site=AMAZON_SALES_ALL_SITES, target_units=100, updated_at=timestamp),
                AmazonMonthlyTarget(year=2026, month=9, model="TN10", site="美国", target_units=30, updated_at=timestamp),
            ])
            db.commit()
            count = db.execute(text("SELECT COUNT(*) FROM amazon_monthly_targets")).scalar_one()
        self.assertEqual(count, 2)

    def test_weekly_targets_can_store_the_same_week_for_different_sites(self):
        database = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(database, tables=[AmazonWeeklyTarget.__table__])
        from sqlalchemy.orm import Session
        with Session(database) as db:
            timestamp = datetime(2026, 9, 17, tzinfo=timezone.utc)
            week = date(2026, 9, 14)
            db.add_all([
                AmazonWeeklyTarget(week_start=week, model="TN10", site=AMAZON_SALES_ALL_SITES, target_units=100, updated_at=timestamp),
                AmazonWeeklyTarget(week_start=week, model="TN10", site="美国", target_units=30, updated_at=timestamp),
                AmazonWeeklyTarget(week_start=week + timedelta(days=7), model="TN10", site="美国", target_units=35, updated_at=timestamp),
            ])
            db.commit()
            count = db.execute(text("SELECT COUNT(*) FROM amazon_weekly_targets")).scalar_one()
        self.assertEqual(count, 3)

    def test_weekly_target_values_read_only_manual_inputs(self):
        item = SimpleNamespace(
            week_start=date(2026, 9, 14),
            **{f"target_{key}": Decimal("10") if key == "units" else None
               for key in AMAZON_SALES_TARGET_FIELDS},
        )
        values = amazon_sales_target_values(item)
        self.assertEqual(set(values), set(AMAZON_SALES_TARGET_FIELDS))
        self.assertEqual(values["units"], 10.0)

    def test_sales_week_time_progress_uses_elapsed_week_days(self):
        week = date(2026, 9, 14)
        week_end = date(2026, 9, 20)
        self.assertEqual(amazon_sales_week_time_progress(week, week_end, date(2026, 9, 13)), 0)
        self.assertAlmostEqual(amazon_sales_week_time_progress(week, week_end, date(2026, 9, 14)), 1 / 7)
        self.assertAlmostEqual(amazon_sales_week_time_progress(week, week_end, date(2026, 9, 17)), 4 / 7)
        self.assertEqual(amazon_sales_week_time_progress(week, week_end, date(2026, 9, 21)), 1)

    def test_week_start_is_normalized_to_monday(self):
        self.assertEqual(normalize_week_start(date(2026, 9, 17)), date(2026, 9, 14))
        self.assertEqual(normalize_week_start(date(2026, 9, 20)), date(2026, 9, 14))

    def test_sales_actuals_recalculate_ratios_from_totals(self):
        rows = [
            {"units": 10, "net_sales": 200, "clicks": 20, "ad_cost": 10, "ad_units": 4, "ad_orders": 3},
            {"units": 15, "net_sales": 300, "clicks": 30, "ad_cost": 30, "ad_units": 6, "ad_orders": 7},
        ]
        actuals = amazon_sales_actuals(rows)
        self.assertEqual(actuals["units"], 25)
        self.assertAlmostEqual(actuals["aov"], 500 / 25)
        self.assertEqual(actuals["net_sales"], 500)
        self.assertEqual(actuals["clicks"], 50)
        self.assertAlmostEqual(actuals["cpc"], 40 / 50)
        self.assertAlmostEqual(actuals["ad_sales_share"], 10 / 25)
        self.assertAlmostEqual(actuals["acoas"], 40 / 500)
        self.assertAlmostEqual(actuals["ad_cvr"], 10 / 50)

    def test_sales_derived_targets_follow_requested_formulas(self):
        targets = {
            "units": 100,
            "aov": 80,
            "cpc": 0.5,
            "ad_sales_share": 0.25,
            "ad_cvr": 0.05,
        }
        derived = amazon_sales_derived_targets(targets)
        self.assertEqual(derived["net_sales"], 8000)
        self.assertEqual(derived["clicks"], 500)
        self.assertEqual(derived["ad_units"], 25)
        self.assertEqual(derived["ad_cost"], 250)
        self.assertAlmostEqual(derived["acoas"], 250 / 8000)

    def test_sales_metric_rows_use_manual_and_derived_targets(self):
        rows = amazon_sales_metric_rows(
            {"units": 100, "aov": 80, "cpc": 0.5, "ad_sales_share": 0.25, "ad_cvr": 0.05},
            {"units": 90, "aov": 70, "net_sales": 6300, "cpc": 0.4, "clicks": 400},
        )
        by_key = {row["key"]: row for row in rows}
        self.assertEqual(by_key["aov"]["target"], 80)
        self.assertEqual(by_key["net_sales"]["target"], 8000)
        self.assertEqual(by_key["clicks"]["label"], "广告点击")
        self.assertEqual(by_key["clicks"]["target"], 500)
        self.assertEqual(by_key["ad_cvr"]["label"], "广告CVR")
        self.assertEqual(by_key["ad_units"]["target"], 25)
        self.assertEqual(by_key["ad_cost"]["target"], 250)
        self.assertAlmostEqual(by_key["acoas"]["target"], 250 / 8000)

    def test_sales_metric_rows_include_target_actual_and_completion(self):
        rows = amazon_sales_metric_rows(
            {"units": 100, "cpc": 1},
            {"units": 90, "cpc": 0.8},
        )
        units = next(row for row in rows if row["key"] == "units")
        cpc = next(row for row in rows if row["key"] == "cpc")
        self.assertEqual((units["target"], units["actual"], units["completion"]["value"]), (100, 90, 0.9))
        self.assertEqual((cpc["target"], cpc["actual"]), (1, 0.8))
        self.assertAlmostEqual(cpc["completion"]["value"], -0.2)

    def test_sales_period_change_uses_absolute_difference_and_metric_direction(self):
        ad_cvr = amazon_sales_period_change("ad_cvr", 0.10, 0.09)
        cpc = amazon_sales_period_change("cpc", 0.90, 1.00)
        aov = amazon_sales_period_change("aov", 110.00, 100.00)
        ad_cost = amazon_sales_period_change("ad_cost", 110.00, 100.00)
        unchanged = amazon_sales_period_change("units", 100, 100)
        missing = amazon_sales_period_change("units", None, 100)
        self.assertAlmostEqual(ad_cvr["value"], 0.01)
        self.assertEqual(ad_cvr["status"], "red")
        self.assertAlmostEqual(cpc["value"], -0.10)
        self.assertEqual(cpc["status"], "red")
        self.assertAlmostEqual(aov["value"], 10.00)
        self.assertEqual(aov["status"], "red")
        self.assertAlmostEqual(ad_cost["value"], 10.00)
        self.assertEqual(ad_cost["status"], "green")
        self.assertEqual(unchanged["status"], "gray")
        self.assertEqual((missing["value"], missing["status"]), (None, ""))

    def test_sales_metric_rows_include_previous_period_difference(self):
        rows = amazon_sales_metric_rows(
            {"units": 100},
            {"units": 110, "cpc": 0.9},
            {"units": 105, "cpc": 1.0},
        )
        by_key = {row["key"]: row for row in rows}
        self.assertAlmostEqual(by_key["units"]["period_comparison"]["value"], 5)
        self.assertEqual(by_key["units"]["period_comparison"]["status"], "red")
        self.assertAlmostEqual(by_key["cpc"]["period_comparison"]["value"], -0.1)
        self.assertEqual(by_key["cpc"]["period_comparison"]["status"], "red")

    def test_previous_month_comparison_uses_same_elapsed_scope(self):
        self.assertEqual(
            amazon_previous_month_comparison_period(
                date(2026, 3, 1), date(2026, 3, 31), date(2026, 3, 20)
            ),
            (date(2026, 2, 1), date(2026, 2, 28), date(2026, 2, 20)),
        )
        self.assertEqual(
            amazon_previous_month_comparison_period(
                date(2026, 3, 1), date(2026, 3, 31), date(2026, 3, 31)
            ),
            (date(2026, 2, 1), date(2026, 2, 28), date(2026, 2, 28)),
        )
        self.assertEqual(
            amazon_previous_month_comparison_period(
                date(2026, 1, 1), date(2026, 1, 31), date(2026, 1, 31)
            ),
            (date(2025, 12, 1), date(2025, 12, 31), date(2025, 12, 31)),
        )

    def test_us_asin_product_mapping_matches_latest_assignment(self):
        expected = {
            "B0GZNNL72W": "TN10-主链接-橙色",
            "B0GMGP9B1D": "TN10-小链接-橙色",
            "B0GR9CDQYG": "TN10-主链接-银色",
            "B0G1YMLFSZ": "TN10-小链接-银色",
        }
        expected_series = {
            "TN10-主链接-橙色": "TN10系列（主链接）汇总",
            "TN10-小链接-橙色": "TN10系列（小链接）汇总",
            "TN10-主链接-银色": "TN10系列（主链接）汇总",
            "TN10-小链接-银色": "TN10系列（小链接）汇总",
        }
        for asin, product in expected.items():
            with self.subTest(asin=asin):
                self.assertEqual(amazon_product("US", asin), product)
                self.assertEqual(amazon_series(product), expected_series[product])

    def test_daily_periods_cover_every_day(self):
        periods = amazon_periods(date(2026, 8, 24), date(2026, 8, 27), "日")
        self.assertEqual([item[0] for item in periods], [
            "2026-08-24", "2026-08-25", "2026-08-26", "2026-08-27"
        ])

    def test_week_periods_are_natural_monday_to_sunday_windows(self):
        periods = amazon_periods(date(2026, 8, 24), date(2026, 8, 31), "周")
        self.assertEqual(periods[0][1:], (date(2026, 8, 24), date(2026, 8, 30)))
        self.assertEqual(periods[1][1:], (date(2026, 8, 31), date(2026, 8, 31)))

    def test_week_periods_clip_partial_natural_weeks_to_selected_range(self):
        periods = amazon_periods(date(2026, 8, 1), date(2026, 8, 14), "周")
        self.assertEqual(
            periods,
            [
                ("2026-08-01~2026-08-02", date(2026, 8, 1), date(2026, 8, 2)),
                ("2026-08-03~2026-08-09", date(2026, 8, 3), date(2026, 8, 9)),
                ("2026-08-10~2026-08-14", date(2026, 8, 10), date(2026, 8, 14)),
            ],
        )

    def test_month_periods_cover_cross_month_range(self):
        periods = amazon_periods(date(2026, 8, 1), date(2026, 9, 30), "月")
        self.assertEqual(periods[0][0], "2026-08")
        self.assertEqual(periods[1][0], "2026-09")


    def test_custom_period_is_the_whole_selected_range(self):
        # A custom range is one period so every store is queried once and the
        # table aggregates by series over exactly the selected dates.
        periods = amazon_periods(date(2026, 8, 3), date(2026, 8, 14), "自定义")
        self.assertEqual(
            periods,
            [("2026-08-03~2026-08-14", date(2026, 8, 3), date(2026, 8, 14))],
        )

    def test_dashboard_accepts_custom_range_and_passes_exact_dates_upstream(self):
        periodic = AsyncMock(return_value={"rows": [], "data_quality": {}})
        environment = {
            "LINGXING_MCP_KEY": "test-mcp-key",
            "LINGXING_SIDS_JSON": json.dumps({"美国": {"sid": 101}}, ensure_ascii=False),
        }
        with patch.dict(os.environ, environment), \
             patch("app.amazon_data_source_mapping_snapshot", new=dict), \
             patch("app.amazon_dashboard_periodic", new=periodic), TestClient(
                 app_module.app, raise_server_exceptions=False,
             ) as client:
            response = client.get(
                "/api/amazon/dashboard"
                "?comparison=%E8%87%AA%E5%AE%9A%E4%B9%89&start_date=2026-10-03&end_date=2026-10-11"
                "&site=%E7%BE%8E%E5%9B%BD"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"rows": [], "data_quality": {}})
        self.assertEqual(periodic.call_args.args[:3], ("自定义", date(2026, 10, 3), date(2026, 10, 11)))

    def test_new_ad_order_share_field_is_preserved(self):
        self.assertIn("ad_order_share", amazon_empty_row("series"))
        self.assertIn("ad_order_share", AMAZON_METRIC_SOURCES["calculated"])

    def test_product_performance_uses_confirmed_upstream_fields(self):
        self.assertEqual(
            optional_metric({"net_amount": "12.5", "amount": "99"}, *AMAZON_SOURCE_FIELDS["performance"]["net_sales"]),
            12.5,
        )
        self.assertEqual(
            optional_metric({"spend": "3.25"}, *AMAZON_SOURCE_FIELDS["performance"]["ad_cost"]),
            3.25,
        )
        self.assertEqual(
            optional_metric({"ads_sales_volume_quantity": "4"}, *AMAZON_SOURCE_FIELDS["performance"]["ad_units"]),
            4.0,
        )
        self.assertEqual(
            optional_metric({"pageViewsTotal": "18"}, *AMAZON_SOURCE_FIELDS["performance"]["page_views"]),
            18.0,
        )

    def test_product_performance_requires_mcp_configuration_and_has_no_openapi_path(self):
        fallback = AsyncMock(return_value={"data": {"list": [{"asin": "B0TEST"}]}})
        quality = {}

        async def call_without_mcp():
            return await fetch_product_performance(
                101, date(2026, 9, 1), date(2026, 9, 7), "周", object(),
                asyncio.Semaphore(1), ["B0TEST"], "USD", quality,
            )

        with patch.dict(os.environ, {}, clear=True), \
             patch("app.lingxing_post", new=fallback):
            with self.assertRaisesRegex(RuntimeError, "领星 MCP 尚未配置"):
                asyncio.run(call_without_mcp())
        fallback.assert_not_awaited()
        result = _performance_data_quality(quality)
        self.assertEqual(result["source"], "mcp")
        self.assertFalse(result["complete"])

    def test_metric_source_mapping_uses_product_performance_for_all_upstream_fields(self):
        self.assertIn("cvr", AMAZON_METRIC_SOURCES["performance"])
        for field in ("impressions", "clicks", "ad_sales", "ad_cost", "ad_units", "ad_orders", "ctr", "cpc", "ad_cvr", "acos"):
            self.assertIn(field, AMAZON_METRIC_SOURCES["performance"])
        self.assertNotIn("ad_report", AMAZON_METRIC_SOURCES)

    def test_mcp_product_money_uses_marketplace_currency_not_account_default(self):
        raw = [{"currency_code": "CNY", "currencyCode": "EUR", "spend": 10}]
        quality = {}
        requests: list[tuple[str | None, str | None]] = []

        async def fake_mcp_product(sid, start, end, client, asin_list, currency_code):
            requests.append((sid, currency_code))
            return raw

        async def call():
            return await fetch_product_performance(
                101, date(2026, 9, 4), date(2026, 9, 4), "日",
                AsyncMock(), asyncio.Semaphore(1), None, "USD", quality,
            )

        with patch("app.lingxing_mcp_key", return_value="test-key"), \
             patch("app.fetch_mcp_product_performance", new=fake_mcp_product):
            rows = asyncio.run(call())

        self.assertEqual(requests, [(101, "USD")])
        self.assertEqual(rows, [{"currency_code": "USD", "spend": 10}])
        self.assertEqual(quality["sources"], {"mcp"})

    def test_dashboard_aggregates_product_performance_metrics(self):
        site_name = next(iter(AMAZON_SITE_CODES))
        product = next(iter(ASIN_MAPPING["US"].values()))
        asin = next(iter(ASIN_MAPPING["US"]))
        series = next(iter(AMAZON_SERIES))
        performance = [{
            "asin": asin,
            "volume": 10,
            "net_amount": 80,
            "amount": 99,
            "order_items": 5,
            "b2b_volume": 1,
            "b2b_order_items": 1,
            "sessions_total": 50,
            "pageViewsTotal": 120,
            "cvr": 0.2,
            "impressions": 100,
            "clicks": 5,
            "ad_sales_amount": 20,
            "spend": 2,
            "ads_sales_volume_quantity": 3,
            "ad_order_quantity": 2,
        }]
        with patch("app.fetch_product_performance", new=AsyncMock(return_value=performance)):
            result = asyncio.run(amazon_dashboard_periodic(
                "日",
                date(2026, 9, 4),
                date(2026, 9, 4),
                site_name,
                set(AMAZON_SERIES),
                set(AMAZON_PRODUCTS),
                {"US": {"sid": 1}},
            ))
        row = next(item for item in result["rows"] if item["product"] == product)
        self.assertEqual(row["net_sales"], 80)
        self.assertEqual(row["ad_cost"], 2)
        self.assertEqual(row["ad_units"], 3)
        self.assertEqual(row["ad_orders"], 2)
        self.assertEqual(row["cpo"], 1)
        self.assertEqual(row["ad_order_share"], 0.4)
        self.assertEqual(row["sessions"], 50)
        self.assertAlmostEqual(row["cvr"], 0.1)
        self.assertEqual(row["page_views"], 120)
        self.assertEqual(row["asin"], asin)
        self.assertEqual(result["mapping"]["sources"], AMAZON_METRIC_SOURCES)

    def test_dashboard_rejects_mixed_currency_in_one_product_group(self):
        asin = next(iter(ASIN_MAPPING["US"]))
        product = ASIN_MAPPING["US"][asin]
        series = amazon_series(product)
        performance = [
            {"asin": asin, "currency_code": "USD", "spend": 10},
            {"asin": asin, "currency_code": "CNY", "spend": 70},
        ]
        with patch("app.fetch_product_performance", new=AsyncMock(return_value=performance)):
            with self.assertRaisesRegex(RuntimeError, "产品表现同一分组返回混合币种"):
                asyncio.run(amazon_dashboard_periodic(
                    "日",
                    date(2026, 9, 4),
                    date(2026, 9, 4),
                    "美国",
                    {series},
                    {product},
                    {"US": {"sid": 1}},
                ))

    def test_ads_chart_rows_recalculate_ratios_from_period_totals(self):
        periodic = {
            "rows": [
                {
                    "period": "2026-09-07~2026-09-13",
                    "period_start": "2026-09-07",
                    "period_end": "2026-09-13",
                    "net_sales": 100,
                    "ad_sales": 30,
                    "ad_cost": 10,
                    "clicks": 50,
                    "ad_orders": 2,
                    "sessions": 80,
                    "page_views": 200,
                },
                {
                    "period": "2026-09-07~2026-09-13",
                    "period_start": "2026-09-07",
                    "period_end": "2026-09-13",
                    "net_sales": 100,
                    "ad_sales": 20,
                    "ad_cost": 10,
                    "clicks": 50,
                    "ad_orders": 3,
                    "sessions": 70,
                    "page_views": 220,
                },
            ]
        }
        row = amazon_ads_chart_rows(periodic)[0]
        self.assertEqual(row["net_sales"], 200)
        self.assertEqual(row["ad_sales"], 50)
        self.assertEqual(row["ad_cost"], 20)
        self.assertAlmostEqual(row["fee_ratio"], 0.1)
        self.assertEqual(row["clicks"], 100)
        self.assertEqual(row["ad_orders"], 5)
        self.assertAlmostEqual(row["ad_cvr"], 0.05)
        self.assertEqual(row["sessions"], 150)
        self.assertEqual(row["page_views"], 420)

    def test_ads_chart_rows_use_backend_iso_week_labels(self):
        rows = amazon_ads_chart_rows({
            "rows": [
                {
                    "period": "2025-12-29~2026-01-04",
                    "period_start": "2025-12-29",
                    "period_end": "2026-01-04",
                    "net_sales": 100,
                },
                {
                    "period": "2026-09-07~2026-09-13",
                    "period_start": "2026-09-07",
                    "period_end": "2026-09-13",
                    "net_sales": 200,
                },
            ]
        })
        self.assertEqual([row["week_label"] for row in rows], ["W01", "W37"])
        self.assertEqual(amazon_week_label("2026-09-14"), "W38")

    def test_ads_chart_rows_keep_requested_weeks_with_missing_data_explicit(self):
        rows = amazon_ads_chart_rows(
            {
                "rows": [{
                    "period": "2026-09-07~2026-09-13",
                    "period_start": "2026-09-07",
                    "period_end": "2026-09-13",
                    "net_sales": 100,
                    "clicks": 20,
                }],
            },
            date(2026, 9, 7),
            date(2026, 9, 20),
        )
        self.assertEqual([row["period_start"] for row in rows], ["2026-09-07", "2026-09-14"])
        self.assertEqual(rows[0]["net_sales"], 100)
        self.assertIsNone(rows[1]["net_sales"])
        self.assertIsNone(rows[1]["clicks"])
        self.assertIsNone(rows[1]["fee_ratio"])
        self.assertIsNone(rows[1]["net_sales"])

    def test_ads_chart_keeps_missing_pv_explicitly_unavailable(self):
        row = amazon_ads_chart_rows({
            "rows": [{
                "period": "2026-09-07~2026-09-13",
                "period_start": "2026-09-07",
                "period_end": "2026-09-13",
                "sessions": 20,
            }]
        })[0]
        self.assertEqual(row["sessions"], 20)
        self.assertIsNone(row["page_views"])

    def test_ads_chart_rows_reject_mixed_currency_money(self):
        periodic = {
            "rows": [
                {"period_start": "2026-09-07", "period_end": "2026-09-13", "currency": "USD", "ad_cost": 10},
                {"period_start": "2026-09-07", "period_end": "2026-09-13", "currency": "EUR", "ad_cost": 10},
            ]
        }
        with self.assertRaisesRegex(ValueError, "多币种"):
            amazon_ads_chart_rows(periodic)

    def test_ads_charts_endpoint_reports_explicit_field_availability(self):
        periodic = {
            "data_quality": {"source": "mcp", "complete": True, "errors": []},
            "rows": [{
                "period": "2026-09-07~2026-09-13",
                "period_start": "2026-09-07",
                "period_end": "2026-09-13",
                "net_sales": 100,
                "ad_sales": 25,
                "ad_cost": 5,
                "clicks": 20,
                "ad_orders": 1,
                "sessions": 30,
                "page_views": None,
            }],
        }

        env = {
            "LINGXING_MCP_KEY": "test-key",
            "LINGXING_SIDS_JSON": json.dumps({"US": {"sid": 101}}),
        }
        periodic_mock = AsyncMock(return_value=periodic)
        with patch.dict(os.environ, env), \
             patch("app.lingxing_store_rows", new=AsyncMock(return_value=[])), \
             patch("app.amazon_data_source_mapping_snapshot", return_value=ASIN_MAPPING), \
             patch("app.amazon_dashboard_periodic", new=periodic_mock):
            result = asyncio.run(amazon_ads_charts(
                date(2026, 9, 7),
                date(2026, 9, 7),
                "全部站点",
                AMAZON_SALES_ALL_MODEL,
                False,
            ))
        self.assertEqual(result["model"], AMAZON_SALES_ALL_MODEL)
        self.assertEqual(periodic_mock.call_args.args[5], set(AMAZON_PRODUCTS))
        self.assertEqual(periodic_mock.call_args.args[4], set(AMAZON_SERIES) | {AMAZON_SALES_TN20_SMALL_SERIES})
        self.assertIsInstance(periodic_mock.call_args.kwargs["history_cutoff"], date)
        self.assertEqual(result["currency"], "USD")
        self.assertTrue(result["field_availability"]["sessions_present"])
        self.assertFalse(result["field_availability"]["page_views_present"])
        self.assertAlmostEqual(result["rows"][0]["fee_ratio"], 0.05)

    def test_product_performance_ad_metrics_sum_sp_sb_sbv_and_sd(self):
        raw = {
            # Deliberately leave the generic count fields at SP-only values.
            # Counts use the typed product-performance dimensions, while money
            # stays on the requested-currency generic fields.
            "clicks": 10,
            "spend": 10,
            "ad_sales_amount": 20,
            "ads_sales_volume_quantity": 2,
            "ad_order_quantity": 1,
            "ad_clicks_sp": 10,
            "ad_clicks_sb": 3,
            "ad_clicks_sbv": 2,
            "ad_clicks_sd": 1,
            "ads_sp_cost": 10,
            "shared_ads_sb_cost": 3,
            "shared_ads_sbv_cost": 2,
            "ads_sd_cost": 1,
            "ads_sp_sales": 20,
            "shared_ads_sb_sales": 6,
            "shared_ads_sbv_sales": 4,
            "ads_sd_sales": 2,
            "ads_sp_sales_volume_quantity": 2,
            "shared_ads_sb_sales_volume_quantity": 1,
            "shared_ads_sbv_sales_volume_quantity": 1,
            "ads_sd_sales_volume_quantity": 1,
            "ad_order_quantity_sp": 1,
            "shared_ad_order_quantity_sb": 1,
            "shared_ad_order_quantity_sbv": 1,
            "ad_order_quantity_sd": 1,
        }
        self.assertEqual(product_performance_ad_totals(raw)["clicks"], 16)
        self.assertNotIn("ad_cost", product_performance_ad_totals(raw))
        self.assertNotIn("ad_sales", product_performance_ad_totals(raw))
        self.assertEqual(product_performance_ad_totals(raw)["ad_units"], 5)
        self.assertEqual(product_performance_ad_totals(raw)["ad_orders"], 4)
        breakdown = product_performance_ad_breakdown(raw)
        self.assertEqual(breakdown["sb"]["clicks"], 3)
        self.assertEqual(breakdown["sbv"]["ad_units"], 1)
        self.assertEqual(breakdown["sd"]["ad_orders"], 1)
        self.assertAlmostEqual(breakdown["sp"]["ad_cost"], 6.25)
        self.assertAlmostEqual(breakdown["sb"]["ad_sales"], 3.75)

    def test_dashboard_uses_generic_money_but_typed_ad_counts(self):
        site_name = next(iter(AMAZON_SITE_CODES))
        asin = next(iter(ASIN_MAPPING["US"]))
        product = ASIN_MAPPING["US"][asin]
        series = amazon_series(product)
        performance = [{
            "asin": asin,
            "clicks": 10,
            "spend": 10,
            "ad_sales_amount": 20,
            "ad_clicks_sp": 10,
            "ad_clicks_sb": 3,
            "ad_clicks_sbv": 2,
            "ad_clicks_sd": 1,
            "ads_sp_cost": 10,
            "shared_ads_sb_cost": 3,
            "shared_ads_sbv_cost": 2,
            "ads_sd_cost": 1,
            "ads_sp_sales": 20,
            "shared_ads_sb_sales": 6,
            "shared_ads_sbv_sales": 4,
            "ads_sd_sales": 2,
        }]

        with patch("app.fetch_product_performance", new=AsyncMock(return_value=performance)):
            result = asyncio.run(amazon_dashboard_periodic(
                "日",
                date(2026, 9, 4),
                date(2026, 9, 4),
                site_name,
                {series},
                {product},
                {"US": {"sid": 1}},
            ))

        row = result["rows"][0]
        self.assertEqual(row["clicks"], 16)
        self.assertEqual(row["ad_cost"], 10)
        self.assertEqual(row["ad_sales"], 20)
        self.assertAlmostEqual(row["ad_breakdown"]["sp"]["ad_cost"], 6.25)
        self.assertAlmostEqual(row["ad_breakdown"]["sb"]["ad_sales"], 3.75)
        self.assertAlmostEqual(
            sum(item["ad_cost"] for item in row["ad_breakdown"].values()),
            row["ad_cost"],
        )

    def test_multi_site_original_currency_is_rejected(self):
        site_names = ["美国", "加拿大"]
        asin = next(iter(ASIN_MAPPING[AMAZON_SITE_CODES[site_names[0]]]))
        product = ASIN_MAPPING[AMAZON_SITE_CODES[site_names[0]]][asin]
        series = amazon_series(product)
        performance = [{"asin": asin, "volume": 1, "net_amount": 10, "sessions_total": 2}]

        async def fake_performance(sid, *args, **kwargs):
            return performance

        with patch("app.fetch_product_performance", new=AsyncMock(side_effect=fake_performance)):
            with self.assertRaisesRegex(ValueError, "统一货币"):
                asyncio.run(amazon_dashboard_periodic(
                    "日",
                    date(2026, 9, 4),
                    date(2026, 9, 4),
                    site_names,
                    {series},
                    {product},
                    {AMAZON_SITE_CODES[site_names[0]]: {"sid": 1}, AMAZON_SITE_CODES[site_names[1]]: {"sid": 2}},
                    [],
                    "original",
                ))

    def test_dashboard_normalizes_settlement_currency_to_requested_currency(self):
        site_names = ["美国", "加拿大"]
        asin = next(iter(ASIN_MAPPING["US"]))
        product = ASIN_MAPPING["US"][asin]
        series = amazon_series(product)
        performance = [{
            "asin": asin,
            "currency_code": "CNY",
            "net_amount": 100,
            "spend": 20,
            "ad_sales_amount": 40,
            "clicks": 10,
        }]

        async def exchange_rates(*args, **kwargs):
            return {"USD": 1.0, "CNY": 0.1, "CAD": 1.2}

        with patch("app.fetch_product_performance", new=AsyncMock(return_value=performance)), \
             patch("app.amazon_usd_exchange_rates", new=AsyncMock(side_effect=exchange_rates)):
            result = asyncio.run(amazon_dashboard_periodic(
                "日", date(2026, 9, 4), date(2026, 9, 4), site_names,
                {series}, {product},
                {AMAZON_SITE_CODES[site_names[0]]: {"sid": 1}, AMAZON_SITE_CODES[site_names[1]]: {"sid": 2}},
                [], "USD",
            ))
        row = result["rows"][0]
        self.assertEqual(result["currency"], "USD")
        self.assertEqual(row["currency"], "USD")
        self.assertAlmostEqual(row["net_sales"], 10)
        self.assertAlmostEqual(row["ad_cost"], 2)
        self.assertAlmostEqual(row["ad_sales"], 4)
        self.assertAlmostEqual(row["cpc"], 0.2)

    def test_dashboard_native_mode_keeps_each_site_currency(self):
        site_names = ["美国", "加拿大"]
        asin = next(iter(ASIN_MAPPING["US"]))
        product = ASIN_MAPPING["US"][asin]
        series = amazon_series(product)

        async def fake_performance(sid, *args, **kwargs):
            return [{
                "asin": asin,
                "currency_code": "CNY",
                "net_amount": 100,
                "spend": 20,
                "ad_sales_amount": 40,
                "clicks": 10,
            }]

        async def exchange_rates(*args, **kwargs):
            return {"USD": 1.0, "CNY": 0.1, "CAD": 1.2}

        with patch("app.fetch_product_performance", new=AsyncMock(side_effect=fake_performance)), \
             patch("app.amazon_usd_exchange_rates", new=AsyncMock(side_effect=exchange_rates)):
            result = asyncio.run(amazon_dashboard_periodic(
                "日", date(2026, 9, 4), date(2026, 9, 4), site_names,
                {series}, {product},
                {AMAZON_SITE_CODES[site_names[0]]: {"sid": 1}, AMAZON_SITE_CODES[site_names[1]]: {"sid": 2}},
                [], "native",
            ))
        self.assertEqual(result["currency"], "native")
        self.assertEqual({row["currency"] for row in result["rows"]}, {"USD", "CAD"})
        for row in result["rows"]:
            self.assertAlmostEqual(row["net_sales"], 10)
            self.assertAlmostEqual(row["ad_cost"], 2)

    def test_dashboard_mcp_rows_normalize_to_each_site_currency(self):
        site_names = ["美国", "加拿大"]
        asin = next(iter(ASIN_MAPPING["US"]))
        product = ASIN_MAPPING["US"][asin]
        series = amazon_series(product)
        sid_map = {
            AMAZON_SITE_CODES[site_names[0]]: {"sid": 101},
            AMAZON_SITE_CODES[site_names[1]]: {"sid": 102},
        }
        calls: list[tuple[int, str]] = []

        async def fake_mcp_product(sid, start, end, client, asin_list, currency_code):
            calls.append((sid, currency_code))
            return [{
                "asin": asin,
                # Exercise an upstream label that differs from the explicit MCP
                # currency request used by this dashboard period.
                "currency_code": "CNY",
                "currencyCode": "EUR",
                "net_amount": 100,
                "spend": 10,
            }]

        async def exchange_rates(*args, **kwargs):
            return {"USD": 1.0, "CAD": 0.7}

        with patch("app.lingxing_mcp_key", return_value="test-key"), \
             patch("app.fetch_mcp_product_performance", new=fake_mcp_product), \
             patch("app.amazon_usd_exchange_rates", new=AsyncMock(side_effect=exchange_rates)):
            result = asyncio.run(amazon_dashboard_periodic(
                "日", date(2026, 9, 4), date(2026, 9, 4), site_names,
                {series}, {product}, sid_map, [], "native",
            ))

        self.assertEqual(calls, [(101, "USD"), (102, "CAD")])
        self.assertEqual(result["currency"], "native")
        self.assertEqual(
            {(row["site"], row["currency"], row["net_sales"], row["ad_cost"]) for row in result["rows"]},
            {("美国", "USD", 100, 10), ("加拿大", "CAD", 100, 10)},
        )

    def test_dashboard_single_site_native_rows_do_not_fetch_fx(self):
        site_name = "德国"
        asin = next(iter(ASIN_MAPPING["DE"]))
        product = ASIN_MAPPING["DE"][asin]
        series = amazon_series(product)
        performance = [{
            "asin": asin,
            "currency_code": "EUR",
            "net_amount": 100,
            "spend": 20,
            "ad_sales_amount": 40,
            "clicks": 10,
        }]
        exchange_rates = AsyncMock()

        with patch("app.fetch_product_performance", new=AsyncMock(return_value=performance)), \
             patch("app.amazon_usd_exchange_rates", new=exchange_rates):
            result = asyncio.run(amazon_dashboard_periodic(
                "日", date(2026, 9, 4), date(2026, 9, 4), [site_name],
                {series}, {product},
                {AMAZON_SITE_CODES[site_name]: {"sid": 101}},
                [], "native",
            ))

        exchange_rates.assert_not_awaited()
        self.assertEqual(result["currency"], "native")
        self.assertEqual({row["currency"] for row in result["rows"]}, {"EUR"})
        self.assertEqual({row["net_sales"] for row in result["rows"]}, {100})

    def test_dashboard_single_site_original_rows_do_not_fetch_fx(self):
        site_name = "日本"
        asin = next(iter(ASIN_MAPPING["JP"]))
        product = ASIN_MAPPING["JP"][asin]
        series = amazon_series(product)
        performance = [{
            "asin": asin,
            "currency_code": "JPY",
            "net_amount": 10000,
            "spend": 2000,
            "ad_sales_amount": 4000,
            "clicks": 10,
        }]
        exchange_rates = AsyncMock()

        with patch("app.fetch_product_performance", new=AsyncMock(return_value=performance)), \
             patch("app.amazon_usd_exchange_rates", new=exchange_rates):
            result = asyncio.run(amazon_dashboard_periodic(
                "日", date(2026, 9, 4), date(2026, 9, 4), [site_name],
                {series}, {product},
                {AMAZON_SITE_CODES[site_name]: {"sid": 101}},
                [], "original",
            ))

        exchange_rates.assert_not_awaited()
        self.assertEqual(result["currency"], "JPY")
        self.assertEqual({row["currency"] for row in result["rows"]}, {"JPY"})
        self.assertEqual({row["net_sales"] for row in result["rows"]}, {10000})


if __name__ == "__main__":
    unittest.main()
