import asyncio
import contextlib
import importlib.util
import io
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT.parent))
import live_activity as a
spec = importlib.util.spec_from_file_location("dashboard", ROOT / "live-monitor.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class DashboardTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_event(self):
        update = SimpleNamespace(effective_chat=SimpleNamespace(type="private"),
                                 effective_user=SimpleNamespace(full_name="Fərid\x1b[31m\nTest",username="ferid_test",id=123456789),
                                 message=SimpleNamespace(text="/start SECRETREFERRAL",web_app_data=None),
                                 callback_query=None)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            await a.observe_telegram(update,None)
        raw = output.getvalue().strip()
        self.assertNotIn("SECRETREFERRAL",raw)
        self.assertNotIn("123456789",raw)
        record = m.parse_bot(raw)
        self.assertEqual(record[:2],("BOT","START"))
        self.assertIn("Fərid",record[2])
        self.assertIn("@ferid_test",record[2])
        self.assertNotIn("\x1b",record[2])
        self.assertNotIn("\n",record[2])
        journal = json.dumps({"MESSAGE":raw,"__REALTIME_TIMESTAMP":str(int(time.time()*1e6))})
        parsed = m.journal_record(journal)
        self.assertEqual(parsed[2],record)
        d=m.Dashboard()
        d.ingest(parsed)
        self.assertEqual(len(d.starts),1)
        for width,height in ((80,24),(120,48),(45,18)):
            lines=d.screen(width,height)
            self.assertLessEqual(len(lines),height)
            self.assertTrue(all(m.visible_width(x[1])<width for x in lines))

    async def test_tracks_real_pending_task(self):
        waiting=asyncio.Event()
        t=a.track_background("SMS_MONITOR",waiting.wait())
        out=io.StringIO()
        with contextlib.redirect_stdout(out):
            hb=asyncio.create_task(a.report_background())
            await asyncio.sleep(.01)
            hb.cancel()
            await asyncio.gather(hb,return_exceptions=True)
        snapshot=m.parse_snapshot(out.getvalue().splitlines()[0])
        self.assertEqual(snapshot["SMS_MONITOR"],[1,1])
        t.cancel()
        await asyncio.gather(t,return_exceptions=True)
        self.assertTrue(t.done())
        a._background["SMS_MONITOR"].clear()

    async def test_privacy_and_existing_events(self):
        self.assertIsNone(m.parse_bot("[live-activity] NUMBER NUMBER_ACTIVATED +994501234567"))
        self.assertEqual(m.parse_bot("[live-activity] NUMBER NUMBER_ACTIVATED +994****4567")[2],"+994****4567")
        self.assertEqual(m.parse_bot("[live-activity] BOT START - -"),("BOT","START","-","-"))
        error=m.parse_operation("[services] fetch error: token=MYSECRET")
        self.assertEqual(error,("ERROR","SERVICE_FETCH_ERROR","-","-"))
        line='127.0.0.1 - - [01/Jan/2027:15:20:33 +0400] "GET /product.php?secret=XYZ HTTP/1.1" 200 53 "-" "-"'
        rec=m.shop_record(line)
        self.assertEqual(rec[2],("SHOP","PRODUCT","GET","200"))
        self.assertEqual(m.time_label(rec[0]),"15:20:33")
        self.assertIsNone(m.parse_snapshot('[live-activity] BG_STATE {"WORKERS": [999,20]}'))
        self.assertIsNone(m.parse_bot('[live-activity] START_NAME []'))
        self.assertIsNone(m.parse_operation("unrelated secret raw log"))
        self.assertEqual(m.parse_operation("[services] cache updated — 13 service(s)")[2],"count=13")

    async def test_status_screen(self):
        d=m.Dashboard()
        d.ingest((time.time(),"probe",({k:"active" for k in (*m.SYSTEM_UNITS,*m.USER_UNITS)},{"cpu":"8%","ram":"450/2000MB","disk":"12%","uptime":"0d 01h"},"ok","listening")))
        d.ingest((time.time(),"snapshot",{n:[e,e] for n,e in m.TASK_LIMITS.items()}))
        d.ingest((time.time(),"event",("BOT","START","Test User @test_user","-")))
        d.ingest((time.time(),"event",("NUMBER","NUMBER_ACTIVATED","+994****4567","-")))
        screen="\n".join(x[1] for x in d.screen(100,30))
        for expected in ("workers=20/20","Test User","NUMBER_ACTIVATED","TUNNEL ACTIVE","SHOP ACTIVE","archive=1/1"):
            self.assertIn(expected,screen)

if __name__=="__main__":
    unittest.main()
