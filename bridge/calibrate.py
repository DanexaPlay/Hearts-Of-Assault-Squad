"""Optional local UI calibration. Captures only MoW, never sends game input."""
import ctypes
from ctypes import wintypes as W
import time
import uuid
from .core import BridgeError,ROOT,config,read_json,write_json
from .desktop import GameDesktop,SIZE
from .map_bank import validate_installed_bank


def record_point(desktop):
    deadline=time.monotonic()+120
    while time.monotonic()<deadline:
        if desktop.u.GetAsyncKeyState(0x1b)&0x8000:raise BridgeError('Calibration cancelled')
        if desktop.u.GetAsyncKeyState(0x77)&0x8000: # F8
            windows=desktop.windows_for('mow')
            if len(windows)!=1:raise BridgeError('Expected one MoW window')
            desktop.handle=windows[0]
            desktop.guard()
            x,y,r,b=desktop.client_bounds()
            cursor=W.POINT()
            if not desktop.u.GetCursorPos(ctypes.byref(cursor)):raise BridgeError('Cursor unavailable')
            point=[round((cursor.x-x)*SIZE[0]/(r-x)),round((cursor.y-y)*SIZE[1]/(b-y))]
            if not (0<point[0]<SIZE[0] and 0<point[1]<SIZE[1]):raise BridgeError('Button outside menu')
            while desktop.u.GetAsyncKeyState(0x77)&0x8000:
                desktop.guard()
                time.sleep(.05)
            return point
        time.sleep(.05)
    raise BridgeError('No calibration point selected in time')


def calibrate():
    cfg=config()
    desktop=GameDesktop(cfg,ROOT)
    desktop.expected=(Path(cfg['mow'])/'mowas_2.exe').resolve()
    directory=ROOT/'runtime/ui-reference'
    directory.mkdir(exist_ok=True,parents=True)
    profile=directory/'profile.json'
    result=read_json(profile) if profile.exists() else {}
    bank=validate_installed_bank(cfg['mow_live_mod'])
    print('Откройте MoW в окне. На каждом шаге наведите мышь на центр указанной кнопки,')
    print('нажмите F8, затем отведите курсор в сторону и не кликайте 2 секунды. Esc отменяет запись.')
    print('После сообщения о снимке вручную перейдите в следующее меню.')
    scenes=[('mow_main','Одиночная игра / Single player'),('mow_single','Кампании / Campaigns'),
            ('mow_campaigns','HOI4 — Men of War'),('mow_map_bank','')]
    for scene,label in scenes:
        buttons=([(s['mission_path'],s['source_map'].split('/')[-1]) for s in bank['slots']]
                 if scene=='mow_map_bank' else [('button',label)])
        points={}
        for key,title in buttons:
            print('F8 → '+title,flush=True)
            points[key]=record_point(desktop)
        time.sleep(2)
        image=desktop.capture()
        filename=scene+'-'+uuid.uuid4().hex+'.png'
        image.save(directory/filename)
        boxes=[[max(x-82,0),max(y-12,0),min(x+82,SIZE[0]),min(y+12,SIZE[1])] for x,y in points.values()]
        if len(boxes)==1:
            x,y=points['button']
            boxes.append([max(0,x-125),max(0,y-58),min(SIZE[0],x+125),min(SIZE[1],y+58)])
        spec={'reference':filename,'box':boxes[0],'boxes':boxes,'tolerance':6}
        if scene=='mow_map_bank':
            if len({tuple(v) for v in points.values()})!=len(points):
                raise BridgeError('Duplicate mission button')
            spec['missions']=points
        else:spec.update(points)
        result[scene]=spec
        print('Снимок готов.',flush=True)
    write_json(profile,result)
    print('Локальный профиль сохранён. Если подсказка запуска не распознана, нажмите пробел в игре вручную.')


if __name__=='__main__':
    try:calibrate()
    except (OSError,ValueError,KeyError) as error:raise SystemExit(str(error))
