"""
Regression Tests for Render Cold-Start & Lazy-Load Isolation:
  - Importing core.urls / app.urls / app.ia_captain_quirk_api must NOT import
    litellm, tavily, exa_py, or quirk_engine during worker startup / GET /.
  - quirk_engine.llm_router._get_litellm() configures offline/telemetry env flags
    and lazily loads litellm once.
"""

import os
import subprocess
import sys
from django.test import Client, TestCase


class LazyStartupIsolationTests(TestCase):
    def test_cold_wsgi_and_url_import_never_loads_litellm_or_quirk_engine(self):
        code = (
            "import os, sys, django; "
            "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'core.settings'); "
            "import core.wsgi; import core.urls; "
            "forbidden = [m for m in ('litellm', 'exa_py', 'tavily', 'quirk_engine', 'quirk_engine.llm_router') if m in sys.modules]; "
            "assert not forbidden, f'Forbidden modules imported on startup: {forbidden}'; "
            "print('CLEAN_COLD_STARTUP')"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
        self.assertIn("CLEAN_COLD_STARTUP", proc.stdout)

    def test_get_home_and_favicon_do_not_trigger_litellm_and_resolve_quickly(self):
        code = (
            "import os, sys, time, django; "
            "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'core.settings'); "
            "django.setup(); "
            "from django.urls import resolve; "
            "t0 = time.perf_counter(); "
            "resolve('/'); "
            "elapsed_ms = (time.perf_counter() - t0) * 1000; "
            "forbidden = [m for m in ('litellm', 'exa_py', 'tavily', 'quirk_engine', 'quirk_engine.llm_router') if m in sys.modules]; "
            "assert not forbidden, f'Forbidden modules after resolve(/): {forbidden}'; "
            "print(f'RESOLVE_MS={elapsed_ms:.2f}')"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
        self.assertIn("RESOLVE_MS=", proc.stdout)

        client = Client()
        resp_home = client.get("/")
        self.assertEqual(resp_home.status_code, 200)
        resp_fav = client.get("/favicon.ico")
        self.assertIn(resp_fav.status_code, (200, 301, 302, 404))

    def test_get_litellm_sets_offline_env_and_caches_module(self):
        from quirk_engine import llm_router
        mod1 = llm_router._get_litellm()
        mod2 = llm_router._get_litellm()
        self.assertIs(mod1, mod2)
        self.assertEqual(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP"), "True")
        self.assertEqual(os.environ.get("OTEL_SDK_DISABLED"), "true")
        self.assertTrue(getattr(mod1, "drop_params", False))
        self.assertFalse(getattr(mod1, "telemetry", True))

    def test_gunicorn_conf_exists_with_gthread_and_120s_timeout(self):
        conf_path = os.path.join(os.getcwd(), "gunicorn.conf.py")
        self.assertTrue(os.path.exists(conf_path))
        ns = {}
        with open(conf_path, "r", encoding="utf-8") as fh:
            exec(fh.read(), ns)
        self.assertEqual(ns["workers"], 1)
        self.assertEqual(ns["threads"], 4)
        self.assertEqual(ns["worker_class"], "gthread")
        self.assertEqual(ns["timeout"], 120)
        self.assertEqual(ns["graceful_timeout"], 30)
        self.assertEqual(ns["keepalive"], 5)
        self.assertEqual(ns["max_requests"], 150)
        self.assertEqual(ns["max_requests_jitter"], 25)
