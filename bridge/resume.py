"""Recover a stopped generation/install without replaying a game command."""
import json
import shutil
import uuid
from pathlib import Path
from .core import BridgeError,Ledger,digest,read_json,write_json


def target_dir(cfg):
    if cfg.get('mow_live_mod'):return Path(cfg['mow_live_mod']).resolve()
    return (Path(cfg['mow'])/'mods/HOI4_MoW_Bridge').resolve()


def restore_install(session,target):
    """Validate every file before rollback. Never clobber unknown edits."""
    # Windows may supply a short (8.3) name for the user's temp directory.
    # Compare both sides of each containment check in the same namespace.
    session=Path(session).resolve()
    target=Path(target).resolve()
    manifest=session/'install-plan.json'
    if not manifest.exists():return
    if target.name!='HOI4_MoW_Bridge':raise BridgeError('Unexpected recovery folder')
    changes=[]
    for entry in read_json(manifest):
        rel=Path(entry['path'])
        dest=target/rel
        backup=session/'install-backup'/rel
        if (rel.anchor or not rel.parts or '..' in rel.parts or dest.is_symlink()
                or not dest.resolve().is_relative_to(target)
                or not backup.resolve().is_relative_to(session/'install-backup')):
            raise BridgeError('Unsafe installation recovery path')
        old=entry.get('old_sha256')
        if entry['existed'] and (not old or digest(backup.read_bytes())!=old):
            raise BridgeError('Missing or changed installation backup: '+str(rel))
        actual=digest(dest.read_bytes()) if dest.exists() else None
        if actual==old:continue
        if actual!=entry.get('new_sha256'):
            raise BridgeError('Unexpected edit after interrupted installation: '+str(rel))
        changes.append((dest,backup,old))
    for dest,backup,old in changes:
        if old is None:
            dest.unlink()
        else:
            tmp=dest.with_name(dest.name+'.'+uuid.uuid4().hex+'.tmp')
            try:
                shutil.copy2(backup,tmp)
                if digest(tmp.read_bytes())!=old:raise BridgeError('Recovery copy changed')
                tmp.replace(dest)
            finally:tmp.unlink(missing_ok=True)
    manifest.rename(session/('rolled-back-'+uuid.uuid4().hex+'.json'))


def finish_install(transfer,install,resuming=False):
    from .transition import install_generated_mod
    p=transfer.pending
    session=Path(p['path'])
    b=read_json(session/'battle.json')
    if b['id']!=p['battle_id']:raise BridgeError('Staged battle changed')
    if resuming and (digest((session/'hoi4-source.hoi4').read_bytes())!=p['snapshot_sha256']
                     or digest((session/'battle.json').read_bytes())!=p['battle_file_sha256']):
        raise BridgeError('Staged snapshot or battle changed')
    ledger=Ledger(session/'ledger.sqlite')
    try:
        row=ledger.db.execute('SELECT status,snapshot FROM battles WHERE id=?',(b['id'],)).fetchone()
        if row is None:ledger.register(b)
        elif row[0]!='exported' or json.loads(row[1])!=b:raise BridgeError('Unexpected staged ledger')
    finally:ledger.db.close()
    if install:
        target=target_dir(transfer.cfg)
        if target!=Path(p['install_target']).resolve():raise BridgeError('Installation path changed during transfer')
        if resuming:
            from .launch_native import running
            if running('mowas_2.exe') or running('mowas_2_ed.exe'):
                raise BridgeError('Close MoW and the editor before restoring an interrupted installation')
            restore_install(session,target)
        p['installation']=install_generated_mod(session/'mow_mod',target,session)
    p['status']='ready'
    transfer._record()


def resume_preparation(transfer,controller,install):
    p=transfer.pending
    if not p or p['status'] not in ('reading_snapshot','installing'):return
    session=Path(p['path'])
    snapshot=session/'hoi4-source.hoi4'
    if not p.get('snapshot_sha256') or digest(snapshot.read_bytes())!=p['snapshot_sha256']:
        raise BridgeError('Missing or changed snapshot. Inspect this interrupted session before continuing')
    if p.get('native_health'):
        if not controller:raise BridgeError('Use the native bridge to resume this session')
        health=controller.health()
        if not health['paused'] or health['game_hour']!=p['native_health']['game_hour']:
            raise BridgeError('Restore the original paused campaign before resuming')
    if p['status']=='installing':
        if install!=bool(p['install_target']):raise BridgeError('Use the original installation mode')
        if controller and transfer.cfg.get('native_return_mode')=='direct':
            from .live import check_outcomes
            check_outcomes(read_json(session/'battle.json'),transfer.cfg)
        finish_install(transfer,install,resuming=True)
    else:
        if (session/'ledger.sqlite').exists() or (session/'install-plan.json').exists():
            raise BridgeError('Unexpected previous installation. Inspection required')
        generated=session/'mow_mod'
        if generated.exists():generated.rename(session/('incomplete-'+uuid.uuid4().hex))
        transfer.prepare(snapshot,install)
