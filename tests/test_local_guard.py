"""What keeps local diarization from dragging the machine down: memory, one at a time, priority. No models."""
import contextlib,io,json,os,signal,subprocess,sys,tempfile,textwrap,unittest,wave
from pathlib import Path
from unittest.mock import patch

from src.core.speech.local import guard,runtime

GB=1e9
REAL_SYSCTL=guard._sysctl
FINE=(1,80,32*2**30)          # pressure level, percent available, bytes of memory
# The worker writes what it was given and how it runs.
ECHO='''
import json,os,sys
request=json.load(open(sys.argv[1]))
json.dump({'request':request,'nice':os.getpriority(os.PRIO_PROCESS,0)},open(request['output'],'w'))
'''


class Case(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name)
        self.figures=FINE;self.said=io.StringIO()
        for patcher in (patch.dict(os.environ,{'OPEN_SCRIBE_LOCAL_HOME':str(self.root/'home')}),
                        patch.object(guard.sys,'platform','darwin'),       # the figures are read on macOS only
                        patch.object(guard,'_sysctl',side_effect=self.read),patch.object(guard,'POLL_SECONDS',0.05),
                        contextlib.redirect_stdout(self.said)):
            patcher.__enter__();self.addCleanup(patcher.__exit__,None,None,None)

    def read(self):
        value=self.figures() if callable(self.figures) else self.figures
        if isinstance(value,Exception):raise value
        return value

    def script(self,text):
        path=self.root/'worker.py';path.write_text(textwrap.dedent(text),encoding='utf-8')
        return [sys.executable,str(path)]

    def audio(self,minutes=1):
        path=self.root/'audio.wav'
        with wave.open(str(path),'wb') as out:
            out.setnchannels(1);out.setsampwidth(1);out.setframerate(100)
            out.writeframes(bytes(int(minutes*6000)))
        return str(path)

    def run_worker(self,text=ECHO,name=runtime.DIARIZE,request=None,timeout=30):
        return runtime.run_worker(name,self.script(text),request or {'audio':self.audio(),'device':'mps'},timeout=timeout)


class MemoryTests(Case):
    def test_the_need_grows_with_the_length_and_matches_the_measurements(self):
        for name,short,long in ((runtime.DIARIZE,2.6,4.3),(runtime.NEMOTRON,2.0,3.5)):
            self.assertAlmostEqual(guard.need_bytes(name,32*60)/GB,short,delta=0.15)
            self.assertAlmostEqual(guard.need_bytes(name,128*60)/GB,long,delta=0.15)

    def test_too_little_available_memory_stops_before_the_worker_starts(self):
        self.figures=(1,10,32*2**30)                        # 3.4 GB available
        with self.assertRaisesRegex(runtime.LocalRuntimeError,'memory'):
            self.run_worker(request={'audio':self.audio(minutes=128)})
        self.assertIn('request',self.run_worker())          # a short recording still fits

    def test_a_machine_already_under_pressure_is_not_loaded(self):
        for level in (2,4):
            self.figures=(level,80,32*2**30)
            with self.assertRaisesRegex(runtime.LocalRuntimeError,'memory pressure'):self.run_worker()

    def test_figures_that_cannot_be_read_do_not_stop_the_run(self):
        for figures in (OSError('no sysctl'),ValueError('unreadable')):
            self.figures=figures
            self.assertIn('request',self.run_worker())

    def test_elsewhere_than_macos_nothing_is_read_and_the_run_goes_on(self):
        self.figures=(4,1,8*2**30)
        with patch.object(guard.sys,'platform','linux'):
            self.assertIn('request',self.run_worker())
            self.assertEqual((guard.pressure_level(),guard.available_bytes()),(None,None))

    def test_the_real_reader_answers_none_rather_than_raising(self):
        with patch.object(guard,'_sysctl',REAL_SYSCTL),patch.object(guard.subprocess,'run',side_effect=OSError('missing')):
            self.assertEqual((guard.pressure_level(),guard.available_bytes()),(None,None))

    def test_a_gpu_limit_goes_to_the_worker_on_mps_only(self):
        sent=self.run_worker()['request']
        self.assertGreater(sent['gpu_memory_bytes'],guard.need_bytes(runtime.DIARIZE,60))
        self.assertNotIn('gpu_memory_bytes',self.run_worker(request={'audio':self.audio(),'device':'cpu'})['request'])


class RunningTests(Case):
    SLEEP='import time\ntime.sleep(20)\n'

    def test_pressure_that_stays_critical_stops_the_worker(self):
        readings=iter([FINE])
        self.figures=lambda:next(readings,(4,80,32*2**30))
        with self.assertRaisesRegex(runtime.LocalRuntimeError,'critical'):self.run_worker(self.SLEEP)

    def test_a_short_spike_does_not(self):
        readings=iter([FINE,(4,80,32*2**30),(4,80,32*2**30)])
        self.figures=lambda:next(readings,FINE)
        slow='import time\ntime.sleep(0.5)\n'+textwrap.dedent(ECHO)
        self.assertIn('request',self.run_worker(slow))

    def test_the_time_limit_still_holds(self):
        with self.assertRaisesRegex(runtime.LocalRuntimeError,'stopped after'):self.run_worker(self.SLEEP,timeout=0.3)

    def test_the_worker_runs_at_lower_priority_and_a_recogniser_does_not(self):
        own=os.getpriority(os.PRIO_PROCESS,0)
        later='import time\ntime.sleep(0.3)\n'+textwrap.dedent(ECHO)
        self.assertGreater(self.run_worker(later)['nice'],own)
        self.assertEqual(self.run_worker(later,name='tinyasr')['nice'],own)

    def test_a_recogniser_is_not_held_back(self):
        self.figures=(4,1,32*2**30)
        self.assertIn('request',self.run_worker(name='tinyasr'))

    def test_a_worker_stopped_by_ctrl_c_is_an_interruption_not_a_failure(self):
        with self.assertRaises(KeyboardInterrupt):
            self.run_worker('import os,signal\nsignal.signal(signal.SIGINT,signal.SIG_DFL)\nos.kill(os.getpid(),signal.SIGINT)\n')

    def test_ctrl_c_while_watching_stays_ctrl_c_and_ends_the_child(self):
        def interrupted():raise KeyboardInterrupt
        readings=iter([FINE])
        self.figures=lambda:next(readings,None) or interrupted()
        with self.assertRaises(KeyboardInterrupt):self.run_worker(self.SLEEP)


class OneAtATimeTests(Case):
    HOLD=textwrap.dedent('''
        import fcntl,sys,time
        stream=open(sys.argv[1],'a')
        fcntl.flock(stream,fcntl.LOCK_EX)
        print('held',flush=True)
        time.sleep(30)
        ''')

    def holder(self):
        (self.root/'home').mkdir(exist_ok=True)
        child=subprocess.Popen([sys.executable,'-c',self.HOLD,str(self.root/'home'/guard.LOCK_NAME)],stdout=subprocess.PIPE,text=True)
        self.addCleanup(child.wait);self.addCleanup(child.kill);self.addCleanup(child.stdout.close)
        self.assertEqual(child.stdout.readline().strip(),'held')
        return child

    def test_a_live_holder_is_waited_for_and_the_wait_is_bounded(self):
        self.holder()
        with patch.object(guard,'LOCK_WAIT_SECONDS',0.3),self.assertRaisesRegex(runtime.LocalRuntimeError,'Another local diarization'):
            self.run_worker()
        self.assertIn('waiting',self.said.getvalue().lower())

    def test_a_dead_holder_does_not_block(self):
        child=self.holder();child.send_signal(signal.SIGKILL);child.wait()
        with patch.object(guard,'LOCK_WAIT_SECONDS',0.3):self.assertIn('request',self.run_worker())

    def test_the_lock_is_given_back_after_a_failure(self):
        with self.assertRaises(runtime.LocalRuntimeError):self.run_worker('raise SystemExit(1)\n')
        with patch.object(guard,'LOCK_WAIT_SECONDS',0.3):self.assertIn('request',self.run_worker())


if __name__=='__main__':unittest.main()
