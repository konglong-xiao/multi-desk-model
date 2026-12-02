"""Codex completion entry points against a fake Windows pipe host.

All records and identities are temporary. No real desktop pipe, worker service,
model provider or inference is used. Tests cover old watcher and subscription entry points.
"""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import completion_wait as wait
import desktop_notify as desktop


class FakeDesktop:
    def __init__(self, project, identity):
        self.project=project; self.identity=identity
        self.name=r'\\.\pipe\model-desk-isolated-'+uuid.uuid4().hex
        self.stopped=threading.Event();self.ready=threading.Event();self.events=[];self.errors=[]
        self.kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        self.kernel.CreateNamedPipeW.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.DWORD,wintypes.DWORD,wintypes.DWORD,wintypes.DWORD,ctypes.c_void_p]
        self.kernel.CreateNamedPipeW.restype=wintypes.HANDLE
        self.kernel.ConnectNamedPipe.argtypes=[wintypes.HANDLE,ctypes.c_void_p]
        self.kernel.ReadFile.argtypes=[wintypes.HANDLE,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(wintypes.DWORD),ctypes.c_void_p]
        self.kernel.WriteFile.argtypes=self.kernel.ReadFile.argtypes
        for name in ['FlushFileBuffers','DisconnectNamedPipe','CloseHandle']:
            getattr(self.kernel,name).argtypes=[wintypes.HANDLE]
        self.thread=threading.Thread(target=self.serve,daemon=True)

    def start(self):
        self.thread.start()
        if not self.ready.wait(3):raise AssertionError('Fixture pipe did not start')

    def read_exact(self,handle,count):
        result=b''
        while len(result)<count:
            buffer=ctypes.create_string_buffer(count-len(result)); got=wintypes.DWORD()
            if not self.kernel.ReadFile(handle,buffer,len(buffer),ctypes.byref(got),None) or not got.value:
                raise OSError('Fixture client disconnected')
            result+=buffer.raw[:got.value]
        return result

    def serve(self):
        while not self.stopped.is_set():
            handle=self.kernel.CreateNamedPipeW(self.name,3,0,1,65536,65536,1000,None)
            if handle==ctypes.c_void_p(-1).value:
                self.errors.append('fixture_pipe_creation');self.ready.set();return
            self.ready.set()
            try:
                connected=self.kernel.ConnectNamedPipe(handle,None)
                if not connected and ctypes.get_last_error()!=535:raise OSError('Fixture connect failed')
                if self.stopped.is_set():break
                size=struct.unpack('<I',self.read_exact(handle,4))[0]
                if size>65536:raise ValueError('Oversize fixture request')
                request=json.loads(self.read_exact(handle,size));params=request['params'];tool=params['tool']
                assert params['threadId']==self.identity==params['arguments']['threadId']
                assert request['method']=='tools/call'
                self.events.append({'tool':tool,'at':time.monotonic()})
                if tool=='read_thread':
                    data={'thread':{'id':self.identity,'cwd':self.project},
                          'turns':[{'id':'fixture-original-turn','status':'completed','startedAt':1,'completedAt':2}]}
                    result={'success':True,'contentItems':[{'type':'inputText','text':json.dumps(data)}]}
                elif tool=='send_message_to_thread':
                    assert params['arguments']['prompt'].startswith('[Model Desk completion event] ')
                    result={'success':True,'contentItems':[]}
                else:raise AssertionError('Fixture permits no other host operation')
                payload=json.dumps({'jsonrpc':'2.0','id':request['id'],'result':result}).encode()
                outgoing=struct.pack('<I',len(payload))+payload
                buffer=ctypes.create_string_buffer(outgoing);written=wintypes.DWORD()
                if not self.kernel.WriteFile(handle,buffer,len(outgoing),ctypes.byref(written),None):raise OSError('Fixture write failed')
                self.kernel.FlushFileBuffers(handle)
            except Exception as error:
                self.errors.append(type(error).__name__)
            finally:
                self.kernel.DisconnectNamedPipe(handle);self.kernel.CloseHandle(handle)

    def stop(self):
        self.stopped.set()
        try:
            with open(self.name,'r+b',buffering=0):pass
        except OSError:pass
        self.thread.join(3)
        if self.thread.is_alive():raise AssertionError('Fixture pipe thread did not stop')


@unittest.skipUnless(os.name=='nt','Windows native pipe integration')
class HiddenCompletionProcessTest(unittest.TestCase):
    def test_subscription_and_legacy_child_cannot_contact_codex(self):
        with tempfile.TemporaryDirectory(prefix='model-desk-completion-process-') as temporary:
            project = Path(temporary)
            identity = str(uuid.uuid4())
            host = FakeDesktop(str(project), identity)
            host.start()
            environment = desktop.child_environment()
            environment.update(CODEX_THREAD_ID=identity, CODEX_APP_TOOLS_PIPE_PATH=host.name)
            options = dict(cwd=project, env=environment, capture_output=True, text=True,
                           encoding='utf-8', timeout=15, **desktop.hidden_options())
            try:
                registration = subprocess.run(
                    [sys.executable, wait.__file__, '--project', str(project), '--tasks', 'fixture-a'],
                    **options)
                self.assertEqual(registration.returncode, 2, registration.stderr)
                self.assertFalse((project / '.model-desk').exists())

                old_request = {'thread_id': identity, 'prompt': '[Model Desk completion event] fixture',
                               'call_id': 'fixture-call'}
                send = subprocess.run([sys.executable, desktop.__file__, '--child', 'send'],
                                      input=json.dumps(old_request), **options)
                self.assertEqual(send.returncode, 1, send.stderr)
                self.assertIn('已关闭', send.stderr)
                self.assertEqual(host.events, [])
                self.assertEqual(host.errors, [])
            finally:
                host.stop()


if __name__ == '__main__':
    unittest.main()
