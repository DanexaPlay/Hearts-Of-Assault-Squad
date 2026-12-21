"""Crash windows, device-dependent placement and configuration regressions."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from bridge.core import BridgeError, choose_map, config, digest, write_json, read_json
from bridge.desktop import viewport, load_profile, GameDesktop
from bridge.live import check_outcomes
from bridge.native import NativeHOI
from bridge.resume import restore_install, resume_preparation
from bridge.transition import AutomaticTransfer, install_generated_mod
from test_live import fixture


class ResumeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.target=self.root/'HOI4_MoW_Bridge'
        self.session=self.root/'session'
        self.src=self.session/'mow_mod'
        self.cfg={'hoi4_user':str(self.root),'mow_live_mod':str(self.target)}

    def test_interrupted_install_recovers_previous_files(self):
        rel=Path('resource/map/single/hmb/battle/0.mi')
        for folder in (self.src,self.target):
            (folder/rel.parent).mkdir(parents=True)
            (folder/'mod.info').write_bytes(b'metadata')
        (self.target/rel).write_bytes(b'old')
        (self.src/rel).write_bytes(b'new')
        (self.src/'added').write_bytes(b'new file')
        install_generated_mod(self.src,self.target,self.session)
        restore_install(self.session,self.target)
        self.assertEqual((self.target/rel).read_bytes(),b'old')
        self.assertFalse((self.target/'added').exists())
        restore_install(self.session,self.target)
        self.assertEqual((self.target/rel).read_bytes(),b'old')

    def test_recovery_rejects_external_changes_before_any_rollback(self):
        self.target.mkdir()
        (self.target/'first').write_bytes(b'new')
        (self.target/'second').write_bytes(b'changed elsewhere')
        write_json(self.session/'install-plan.json',[
            {'path':name,'existed':False,'new_sha256':digest(b'new')} for name in ('first','second')])
        with self.assertRaises(BridgeError):restore_install(self.session,self.target)
        self.assertTrue((self.target/'first').exists())
        self.assertEqual((self.target/'second').read_bytes(),b'changed elsewhere')

    def test_reading_recovers_only_a_verified_snapshot(self):
        worker=AutomaticTransfer(self.cfg,self.root/'sessions')
        p=worker.request('HMB_REQUEST: country=GER seq=1')
        p.update(status='reading_snapshot',snapshot_sha256=digest(b'original'))
        worker._record()
        saved=Path(p['path'])/'hoi4-source.hoi4'
        saved.write_bytes(b'changed')
        resumed=AutomaticTransfer(self.cfg,worker.root)
        with patch.object(resumed,'prepare') as prepare:
            with self.assertRaises(BridgeError):resume_preparation(resumed,None,True)
            prepare.assert_not_called()
            saved.write_bytes(b'original')
            resume_preparation(resumed,None,True)
            prepare.assert_called_once_with(saved,True)

    def test_reused_sequence_after_release(self):
        worker=AutomaticTransfer(self.cfg,self.root/'sessions')
        line='HMB_REQUEST: country=GER seq=1'
        old=worker.request(line)
        self.assertIsNone(worker.request(line))
        old['status']='result_ready'
        worker.release()
        self.assertNotEqual(worker.request(line)['path'],old['path'])

    def test_preflight_refuses_encirclement_before_any_write(self):
        b,_,state=fixture()
        b['snapshot_date']='date'
        with patch('bridge.live.LiveHOI') as client, patch('bridge.geography.neighbors',return_value=set()):
            client.return_value.client.health.return_value=dict(paused=True,date='date',game_hour=100)
            client.return_value.inspect.return_value=state
            with self.assertRaisesRegex(BridgeError,'No safe friendly retreat'):
                check_outcomes(b,{'hoi4':'test'})
            client.return_value.apply.assert_not_called()

    def test_preflight_both_sides_read_only(self):
        b,_,state=fixture()
        b['snapshot_date']='date'
        with patch('bridge.live.LiveHOI') as client, patch('bridge.geography.neighbors',return_value={30}),patch(
            'bridge.formations.unit_definitions',return_value={'infantry':{'max_strength':100}}) as definitions:
            client.return_value.client.health.return_value=dict(paused=True,date='date',game_hour=100)
            client.return_value.inspect.return_value=state
            check_outcomes(b,{'hoi4':'test'})
            self.assertEqual(client.return_value.inspect.call_count,2)
            self.assertEqual(definitions.call_count,2)
            client.return_value.apply.assert_not_called()

    def test_defaults_follow_configured_port(self):
        with patch('bridge.core.config',return_value={'hoi4_native_port':18888}):
            self.assertEqual(NativeHOI().url,'http://127.0.0.1:18888')
            self.assertEqual(NativeHOI(17777).url,'http://127.0.0.1:17777')

    def test_desert_requires_installed_slot(self):
        cfg={**config(),'_installed_maps':{'multi/1v1_road'}}
        selected,warning=choose_map('desert',cfg=cfg)
        self.assertEqual(selected,'multi/1v1_road')
        self.assertIn('approximation',warning)
        cfg['_installed_maps']=set()
        with self.assertRaises(BridgeError):choose_map('desert',cfg=cfg)

    def test_local_ui_overrides_bundled(self):
        write_json(self.root/'assets/mow-ui/profile.json',{'mow_main':{'reference':'base.png','bundled':True},
                                                          'mow_start':{'reference':'start.png'}})
        write_json(self.root/'runtime/ui-reference/profile.json',{'mow_main':{'reference':'custom.png'}})
        profile=load_profile(self.root)
        self.assertEqual(profile['mow_main'],{'reference':'custom.png'})
        self.assertEqual(profile['mow_start']['reference'],'start.png')

    def test_secondary_monitor_and_common_resolutions(self):
        self.assertEqual(viewport(-1920,0,1920,1200),(-1920,0,0,1200))
        for width,height in ((1920,1080),(2560,1440),(3840,2160),(1366,768)):
            x,y,r,b=viewport(-width,-100,width,height)
            self.assertAlmostEqual((x+r)/2,-width/2,delta=1)
            self.assertEqual((y,b),(-100,height-100))
            self.assertAlmostEqual((r-x)/(b-y),1.6,delta=.002)
        with self.assertRaises(BridgeError):viewport(0,0,3440,1440)

    def test_no_click_on_window_move(self):
        d=object.__new__(GameDesktop)
        d.u=Mock()
        d.matches=Mock(return_value=True)
        d.guard=Mock()
        d.bounds=(0,0,1920,1200)
        d.client_bounds=Mock(return_value=(-1920,0,0,1200))
        with self.assertRaises(BridgeError):d.click('mow_main',850,233)
        d.u.mouse_event.assert_not_called()

    def test_recovery_rejects_parent_escape(self):
        self.target.mkdir()
        outside=self.root/'outside'
        outside.write_bytes(b'keep')
        write_json(self.session/'install-plan.json',[
            {'path':'../outside','existed':False,'new_sha256':digest(b'keep')}])
        with self.assertRaisesRegex(BridgeError,'Unsafe'):restore_install(self.session,self.target)
        self.assertEqual(outside.read_bytes(),b'keep')

    def test_profile_requires_complete_gem_blocks(self):
        from bridge.compatibility import check_profile
        profile=self.root/'game_progress.set'
        for data in (b'',b'{{}',b'\xff\xff'):
            profile.write_bytes(data)
            with self.assertRaisesRegex(BridgeError,'game_progress'):check_profile(profile)
        profile.write_text('{profile {name "Игрок }"}}',encoding='utf-8-sig')
        check_profile(profile)

    def test_share_report_omits_personal_paths_and_logs(self):
        from bridge.compatibility import diagnose
        (self.root/'VERSION').write_text('0.2.1-experimental')
        root=self.root/'sessions/automatic'
        session=root/('a'*32)
        write_json(root/'active-transition.json',{'session':str(session)})
        write_json(session/'transition.json',{'status':'result_ready','native_return_stage':'check_blocked',
                   'battle_id':'b'*32,'requested_at_ns':1,'driver_error':'private-name'})
        cfg={**self.cfg,'mow_progress':'private-name','hoi4':'private-name','mow':'private-name'}
        with patch('bridge.core.ROOT',self.root),patch('bridge.compatibility.check_mow',side_effect=OSError('private-name')):
            report=diagnose(cfg,share=True)
        self.assertNotIn('private-name',str(report))
        self.assertNotIn(str(self.root),str(report))
        self.assertEqual(report['transfer']['stage'],'check_blocked')
        self.assertEqual(report['transfer']['battle_id'],'b'*32)
        self.assertFalse(report['ok'])
