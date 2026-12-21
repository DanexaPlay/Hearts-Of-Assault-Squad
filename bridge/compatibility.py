"""Compatibility checks run before either game is started."""
from pathlib import Path
import ctypes
import os
import sys
import zipfile
from .core import BridgeError


def check_dependencies():
    try:
        import numpy
        from PIL import Image, ImageGrab
        if not hasattr(Image.Image,'get_flattened_data'):
            raise ImportError('Pillow lacks get_flattened_data')
        numpy.asarray(Image.new('RGB',(1,1)))
    except (ImportError,OSError) as exc:
        raise BridgeError('Install dependencies using the bridge Python: '
                          'Run_Python.cmd -m pip install -r requirements.txt. '+str(exc)) from exc


def file_version(path):
    """Read the fixed part of a Windows version resource, independent of locale."""
    from ctypes import wintypes as w
    lib=ctypes.WinDLL('version',use_last_error=True)
    lib.GetFileVersionInfoSizeW.argtypes=[w.LPCWSTR,ctypes.POINTER(w.DWORD)]
    lib.GetFileVersionInfoSizeW.restype=w.DWORD
    lib.GetFileVersionInfoW.argtypes=[w.LPCWSTR,w.DWORD,w.DWORD,w.LPVOID]
    lib.VerQueryValueW.argtypes=[w.LPCVOID,w.LPCWSTR,ctypes.POINTER(w.LPVOID),ctypes.POINTER(w.UINT)]
    name=str(path)
    size=lib.GetFileVersionInfoSizeW(name,None)
    if not size:return None
    data=ctypes.create_string_buffer(size)
    ptr=w.LPVOID()
    length=w.UINT()
    if not lib.GetFileVersionInfoW(name,0,size,data):return None
    if not lib.VerQueryValueW(data,'\\',ctypes.byref(ptr),ctypes.byref(length)) or length.value<16:return None
    values=ctypes.cast(ptr,ctypes.POINTER(w.DWORD))
    if values[0]!=0xFEEF04BD:return None
    return (values[2]>>16,values[2]&65535,values[3]>>16,values[3]&65535)


def check_mow(cfg):
    root=Path(cfg['mow'])
    version=file_version(root/'mowas_2.exe') if os.name=='nt' else None
    if version and any(version) and version[:3]!=(3,262,1) and version!=(3,262,0,1):
        raise BridgeError('Unsupported MoW build '+'.'.join(map(str,version))+'. Expected 3.262.1')
    if not version or not any(version):
        print('MoW version resource unavailable. Verify 3.262.1 manually. Checking archives.',file=sys.stderr,flush=True)
    for name in ('map.pak','gamelogic.pak'):
        if not zipfile.is_zipfile(root/'resource'/name):
            raise BridgeError('Missing or unreadable MoW archive: '+name)
    check_profile(Path(cfg['mow_progress']))


def check_profile(path):
    from .gem import blocks
    if not path.is_file():
        raise BridgeError('Selected MoW profile is missing. Run Install.cmd --mow-progress with the active profile.')
    try:
        text=path.read_text(encoding='utf-8-sig')
        if not sum(1 for _ in blocks(text)):
            raise BridgeError('Empty profile')
    except ValueError as exc:
        raise BridgeError('Invalid or incomplete game_progress.set. Check the selected MoW profile and retry.') from exc


def verify_running_game(cfg,pids):
    from ctypes import wintypes as w
    from native_trial.probe import signature,SIGNATURE
    if len(pids)!=1:raise BridgeError('Expected exactly one HOI4 process')
    api=ctypes.WinDLL('kernel32',use_last_error=True)
    api.OpenProcess.argtypes=[w.DWORD,w.BOOL,w.DWORD]
    api.OpenProcess.restype=w.HANDLE
    api.CloseHandle.argtypes=[w.HANDLE]
    api.QueryFullProcessImageNameW.argtypes=[w.HANDLE,w.DWORD,w.LPWSTR,ctypes.POINTER(w.DWORD)]
    handle=api.OpenProcess(0x1000,False,pids[0])
    if not handle:raise BridgeError('Cannot identify the running HOI4 installation')
    try:
        size=w.DWORD(32768)
        path=ctypes.create_unicode_buffer(size.value)
        if not api.QueryFullProcessImageNameW(handle,0,path,ctypes.byref(size)):
            raise BridgeError('Cannot verify HOI4 path')
        exe=Path(path.value).resolve()
        if exe!=(Path(cfg['hoi4'])/'hoi4.exe').resolve() or signature(exe)!=SIGNATURE:
            raise BridgeError('Wrong running HOI4 installation or build')
    finally:api.CloseHandle(handle)


def diagnose(cfg,share=False):
    """No changes, no game startup and no HTTP calls."""
    import platform
    from .map_bank import validate_installed_bank
    from .native import NativeHOI
    from .core import ROOT
    report={'bridge_version':(ROOT/'VERSION').read_text(encoding='utf8').strip(),
            'platform':platform.system(),'python':platform.python_version(),
            'python_x64':sys.maxsize>2**32,'required_hoi4':NativeHOI.VERSION,
            'required_mow':'3.262.1','native_port':cfg.get('hoi4_native_port',17389),
            'menu_mode':cfg.get('mow_menu_mode','auto'),'checks':{}}
    def check(name,operation):
        try:
            operation()
            report['checks'][name]='ok'
        except (ValueError,OSError,KeyError,ImportError,RuntimeError) as error:
            report['checks'][name]=type(error).__name__ if share else str(error)
    def hoi():
        from native_trial.probe import signature,SIGNATURE
        if signature(Path(cfg['hoi4'])/'hoi4.exe')!=SIGNATURE:raise BridgeError('Unsupported HOI4 build')
    def connection():
        target=Path(cfg['mow'])/'mods/HOI4_MoW_Bridge'
        if not target.is_dir() or target.resolve()!=Path(cfg['mow_live_mod']).resolve():
            raise BridgeError('MoW mod is not linked to this installation')
    def runtime():
        from .core import read_json,digest
        folder=ROOT/'native_trial'
        for name,expected in read_json(folder/'manifest.json')['binaries'].items():
            if digest((folder/name).read_bytes())!=expected:raise BridgeError('Wrong runtime: '+name)
    check('dependencies',check_dependencies)
    check('hoi4',hoi)
    check('native_runtime',runtime)
    check('mow',lambda:check_mow(cfg))
    check('mod_link',connection)
    if cfg.get('preinstalled_map_slots'):check('map_bank',lambda:validate_installed_bank(cfg['mow_live_mod']))
    if not share:
        report['profile']=str(cfg['mow_progress'])
    else:
        if report['menu_mode'] not in ('manual','auto'):report['menu_mode']='unknown'
        if type(report['native_port']) is not int:report['native_port']=None
    report['transfer']=transfer_summary(ROOT/'sessions/automatic')
    report['ok']=report['platform']=='Windows' and report['python_x64'] and all(s=='ok' for s in report['checks'].values())
    return report


def transfer_summary(root):
    """Only emit known identifiers and counters, never free-form logs or paths."""
    import re
    import time
    from .core import read_json
    active=root/'active-transition.json'
    if not active.is_file():return {'stage':'idle'}
    try:
        session=Path(read_json(active)['session']).resolve()
        if session.parent!=root.resolve() or not re.fullmatch('[0-9a-f]{32}',session.name):
            raise BridgeError('Unknown session')
        data=read_json(session/'transition.json')
        stage=data.get('native_return_stage') or data['status']
        if stage not in ('waiting_snapshot','reading_snapshot','installing','ready','mission_loaded',
                         'result_ready','checking_direct','check_blocked','applying_direct','preparing',
                         'loading','verified','mission_exited','failed','return_abandoned'):
            stage='unknown'
        summary={'session_id':session.name,'stage':stage,
                 'elapsed_seconds':max(0,(time.time_ns()-int(data['requested_at_ns']))//10**9)}
        if re.fullmatch('[0-9a-f]{32}',str(data.get('battle_id',''))):
            summary['battle_id']=data['battle_id']
        return summary
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RuntimeError):
        return {'stage':'unreadable'}
