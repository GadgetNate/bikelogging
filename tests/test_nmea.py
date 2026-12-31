import importlib.util
import math
import os
import sqlite3
import threading
from http.client import HTTPConnection
from pathlib import Path

os.environ['BIKELOGGER_DATA'] = '/tmp/bikelogger-test-data'
os.environ['BIKELOGGER_LOG'] = '/tmp/bikelogger-test-log'

spec = importlib.util.spec_from_file_location('bikelogger', str(Path(__file__).resolve().parents[1] / 'bikelogger' / 'bikelogger.py'))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

def test_parse_gga():
    raw = '$GNGGA,014217.00,2929.69095,N,09507.78775,W,2,12,1.03,5.5,M,-24.1,M,,*7B'
    d = mod.parse_nmea(raw)
    assert round(d['lat'], 6) == 29.494849
    assert round(d['lon'], 6) == -95.129796
    assert d['fix_quality'] == 2
    assert d['sats'] == 12

def test_signed_16():
    assert mod.signed_16(0x34, 0x12) == 0x1234
    assert mod.signed_16(0x00, 0x80) == -32768
    assert mod.signed_16_be(0xFF, 0xFE) == -2

class FakeIMUBus:
    def __init__(self):
        self.writes = []

    def read_byte_data(self, addr, register):
        if addr == 0x6B and register == 0x0F:
            return 0xD4
        raise OSError('device not present')

    def write_byte_data(self, addr, register, value):
        self.writes.append((addr, register, value))

    def read_i2c_block_data(self, addr, register, length):
        assert length == 6
        if addr == 0x19:
            return [0x00, 0x40, 0x00, 0xE0, 0x00, 0x10]
        if addr == 0x6B:
            return [0x64, 0x00, 0x9C, 0xFF, 0x00, 0x80]
        if addr == 0x1E:
            return [0x04, 0x4C, 0xFC, 0x2C, 0x02, 0x26]
        raise OSError('unexpected address')

def test_minimu9_v2_read_and_scale():
    bus = FakeIMUBus()
    sensor = mod.MiniIMU9V2(bus, 0x19, 0x1E, [0x6B, 0x6A])
    data = sensor.read()

    assert sensor.gyro_addr == 0x6B
    assert data['accel_x_raw'] == 1024
    assert data['accel_y_raw'] == -512
    assert data['accel_z_raw'] == 256
    assert math.isclose(data['accel_x_g'], 1.024)
    assert data['gyro_x_raw'] == 100
    assert data['gyro_y_raw'] == -100
    assert data['gyro_z_raw'] == -32768
    assert math.isclose(data['gyro_x_dps'], 0.875)
    assert data['mag_x_raw'] == 1100
    assert data['mag_y_raw'] == 550
    assert data['mag_z_raw'] == -980
    assert math.isclose(data['mag_x_gauss'], 1.0)
    assert math.isclose(data['mag_y_gauss'], 0.5)
    assert math.isclose(data['mag_z_gauss'], -1.0)

class FakeLSM303Bus(FakeIMUBus):
    def read_byte_data(self, addr, register):
        raise OSError('gyro not installed')

def test_lsm303dlhc_logs_without_gyro():
    bus = FakeLSM303Bus()
    sensor = mod.MiniIMU9V2(bus, 0x19, 0x1E, [0x6B, 0x6A])
    data = sensor.read()

    assert sensor.gyro_addr is None
    assert math.isclose(data['accel_x_g'], 1.024)
    assert data['gyro_x_raw'] is None
    assert data['gyro_x_dps'] is None
    assert math.isclose(data['mag_x_gauss'], 1.0)
    assert not any(write[0] in (0x6A, 0x6B) for write in bus.writes)

def test_parse_iw_scan_hotspots():
    text = '''
BSS 30:57:8e:ef:7a:a3(on wlan0)
        freq: 2412.0
        signal: -47.00 dBm
        SSID: OurPlace
BSS c8:c6:fe:27:c6:83(on wlan0)
        freq: 5180
        signal: -51.00 dBm
        SSID:
BSS Load:
        signal: -1.00 dBm
'''
    rows = mod.parse_iw_scan(text, 'wlan0')

    assert rows == [
        {'iface':'wlan0','bssid':'30:57:8e:ef:7a:a3','freq_mhz':2412,'channel':1,'signal_dbm':-47.0,'ssid':'OurPlace'},
        {'iface':'wlan0','bssid':'c8:c6:fe:27:c6:83','freq_mhz':5180,'channel':36,'signal_dbm':-51.0,'ssid':'(hidden)'}
    ]

def test_wifi_channel_mapping():
    assert mod.wifi_channel(2412) == 1
    assert mod.wifi_channel(2484) == 14
    assert mod.wifi_channel(5180) == 36
    assert mod.wifi_channel(5955) == 1
    assert mod.wifi_channel(1234) is None

class FakeUPSHatBus:
    def __init__(self):
        self.writes = []
        self.registers = {
            0x01: [0xFC, 0x18],
            0x02: [0x38, 0x40],
            0x03: [0x07, 0x08],
            0x04: [0xEC, 0x78]
        }

    def write_i2c_block_data(self, addr, register, data):
        self.writes.append((addr, register, data))

    def read_i2c_block_data(self, addr, register, length):
        assert addr in (0x42, 0x43)
        assert length == 2
        return self.registers[register]

def test_waveshare_ups_hat_read_and_scale():
    bus = FakeUPSHatBus()
    sensor = mod.WaveshareUPSHat(bus, 0x42, 6.0, 8.4, 'B')
    data = sensor.read()

    assert (0x42, 0x05, [0x10, 0x00]) in bus.writes
    assert (0x42, 0x00, [0x39, 0x9F]) in bus.writes
    assert math.isclose(data['bus_voltage_v'], 7.2)
    assert math.isclose(data['shunt_voltage_mv'], -10.0)
    assert math.isclose(data['supply_voltage_v'], 7.19)
    assert math.isclose(data['current_ma'], -500.0)
    assert math.isclose(data['power_w'], 3.6)
    assert math.isclose(data['battery_percent'], 50.0)
    assert data['state'] == 'discharging'

def test_waveshare_ups_hat_d_read_and_scale():
    bus = FakeUPSHatBus()
    sensor = mod.WaveshareUPSHat(bus, 0x43, 3.0, 4.2, 'D')
    data = sensor.read()

    assert (0x43, 0x05, [0x68, 0xF4]) in bus.writes
    assert (0x43, 0x00, [0x0E, 0xEF]) in bus.writes
    assert math.isclose(data['bus_voltage_v'], 7.2)
    assert math.isclose(data['current_ma'], 762.0)
    assert math.isclose(data['power_w'], 5.4864)
    assert data['model'] == 'Waveshare UPS HAT (D)'
    assert data['state'] == 'charging'

def test_waveshare_ups_hat_rejects_invalid_voltage_range():
    try:
        mod.WaveshareUPSHat(FakeUPSHatBus(), 0x42, 8.4, 6.0)
        assert False
    except ValueError:
        pass

def test_waveshare_ups_hat_rejects_unknown_model():
    try:
        mod.WaveshareUPSHat(FakeUPSHatBus(), 0x43, 3.0, 4.2, 'Z')
        assert False
    except ValueError:
        pass

def test_parse_btmgmt_devices():
    output = '''
Discovery started
hci0 dev_found: AA:BB:CC:DD:EE:01 type LE Random rssi -72 flags 0x0000 name Bike Sensor
hci0 dev_found: AA:BB:CC:DD:EE:02 type BR/EDR rssi -41 flags 0x0000 eir_len 12
hci0 dev_found: AA:BB:CC:DD:EE:01 type LE Random rssi -58 flags 0x0000 name Bike Sensor
'''
    rows = mod.parse_btmgmt_devices(output)

    assert len(rows) == 2
    assert rows[0]['address'] == 'AA:BB:CC:DD:EE:02'
    assert rows[0]['address_type'] == 'BR/EDR'
    assert rows[1]['address'] == 'AA:BB:CC:DD:EE:01'
    assert rows[1]['name'] == 'Bike Sensor'
    assert rows[1]['rssi_dbm'] == -58

def test_parse_btmgmt_devices_multiline_name_and_ansi():
    output = '\x1b[0mhci1 dev_found: 11:22:33:44:55:66 type LE Public rssi -63 flags 0x0004\nname Heart Rate Monitor\n'
    rows = mod.parse_btmgmt_devices(output)

    assert rows == [{
        'adapter':'hci1',
        'address':'11:22:33:44:55:66',
        'address_type':'LE Public',
        'rssi_dbm':-63,
        'flags':'0x0004',
        'raw_lines':[
            'hci1 dev_found: 11:22:33:44:55:66 type LE Public rssi -63 flags 0x0004',
            'name Heart Rate Monitor'
        ],
        'name':'Heart Rate Monitor'
    }]

def test_parse_bluetoothctl_devices_with_rssi_and_names():
    scan = '''
SetDiscoveryFilter success
Discovery started
[\x1b[0;92mNEW\x1b[0m] Device 98:17:3C:F8:9D:E3 ihoment_H6008_9DE3
[\x1b[0;93mCHG\x1b[0m] Device 98:17:3C:F8:9D:E3 RSSI: 0xffffffb3 (-77)
[\x1b[0;93mCHG\x1b[0m] Device 74:02:E1:BC:44:A1 RSSI: 0xffffffa9 (-87)
[\x1b[0;93mCHG\x1b[0m] Device 74:02:E1:BC:44:A1 Name: Bike Sensor
[\x1b[0;93mCHG\x1b[0m] Device 74:02:E1:BC:44:A1 TxPower: 0x0008 (8)
'''
    known = '''
Device 98:17:3C:F8:9D:E3 ihoment_H6008_9DE3
Device 74:02:E1:BC:44:A1 Bike Sensor
Device AA:BB:CC:DD:EE:FF stale-device
'''
    rows = mod.parse_bluetoothctl_devices(scan,known)

    assert rows == [
        {'adapter':'hci0','address':'98:17:3C:F8:9D:E3','address_type':'BlueZ','rssi_dbm':-77,'flags':'','name':'ihoment_H6008_9DE3'},
        {'adapter':'hci0','address':'74:02:E1:BC:44:A1','address_type':'BlueZ','rssi_dbm':-87,'flags':'','name':'Bike Sensor'}
    ]

def test_parse_bluetoothctl_devices_keeps_new_device_without_rssi():
    rows = mod.parse_bluetoothctl_devices('[NEW] Device 63:99:F8:D9:D0:60 63-99-F8-D9-D0-60')

    assert rows == [{
        'adapter':'hci0',
        'address':'63:99:F8:D9:D0:60',
        'address_type':'BlueZ',
        'rssi_dbm':None,
        'flags':''
    }]

def test_dashboard_helpers_escape_content():
    table = mod.data_table([{'name':'<script>','rssi':-40}],[('name','Name'),('rssi','RSSI')])
    page = mod.page('Test <title>', table, refresh=5)

    assert '&lt;script&gt;' in page
    assert '<script>' not in page
    assert 'content="5"' in page

def test_load_version_fallback():
    original = mod.VERSION_PATH
    try:
        mod.VERSION_PATH = Path('/tmp/bikelogger-version-does-not-exist.json')
        os.environ['BIKELOGGER_VERSION'] = 'test-version'
        assert mod.load_version() == {'commit':'test-version','installed_at':None}
    finally:
        mod.VERSION_PATH = original
        os.environ.pop('BIKELOGGER_VERSION',None)

def test_load_version_file(tmp_path=None):
    path = Path('/tmp/bikelogger-test-version.json')
    original = mod.VERSION_PATH
    try:
        path.write_text('{"commit":"abc123","installed_at":"2026-06-09T01:02:03Z"}')
        mod.VERSION_PATH = path
        assert mod.load_version() == {'commit':'abc123','installed_at':'2026-06-09T01:02:03Z'}
    finally:
        mod.VERSION_PATH = original
        path.unlink(missing_ok=True)

def test_handler_redirect_uses_see_other():
    class FakeHandler:
        def __init__(self):
            self.code = None
            self.headers = []
            self.ended = False
        def send_response(self, code):
            self.code = code
        def send_header(self, name, value):
            self.headers.append((name,value))
        def end_headers(self):
            self.ended = True

    handler = FakeHandler()
    mod.Handler.redirect(handler,'/')

    assert handler.code == 303
    assert ('Location','/') in handler.headers
    assert ('Content-Length','0') in handler.headers
    assert ('Cache-Control','no-store') in handler.headers
    assert handler.ended

def test_camera_transform_options():
    assert mod.camera_transform_options(0) == {'hflip':0,'vflip':0}
    assert mod.camera_transform_options(180) == {'hflip':1,'vflip':1}
    try:
        mod.camera_transform_options(90)
        assert False
    except ValueError:
        pass

def test_usb_video_device_prefers_webcam_over_pi_nodes():
    original_devices = mod.live_camera_devices
    original_config = mod.CONFIG.copy()
    try:
        mod.CONFIG.pop('usb_video_device', None)
        mod.CONFIG.pop('live_camera_device', None)
        mod.CONFIG.pop('usb_camera_device', None)
        mod.live_camera_devices = lambda: [
            {'path':'/dev/video0','name':'unicam-image'},
            {'path':'/dev/video10','name':'bcm2835-codec-decode'},
            {'path':'/dev/video2','name':'HD Pro Webcam C920'},
            {'path':'/dev/video3','name':'HD Pro Webcam C920'},
        ]

        assert mod.usb_video_device() == '/dev/video2'
        assert mod.live_camera_device() == '/dev/video2'
    finally:
        mod.live_camera_devices = original_devices
        mod.CONFIG.clear()
        mod.CONFIG.update(original_config)

def test_nmea_checksum_validation():
    valid = '$GNGGA,014217.00,2929.69095,N,09507.78775,W,2,12,1.03,5.5,M,-24.1,M,,*7B'
    invalid = '$GNGGA,014217.00,2929.69095,N,09507.78775,W,2,12,1.03,5.5,M,-24.1,M,,*00'
    missing = '$GNGGA,014217.00,2929.69095,N,09507.78775,W,2,12,1.03,5.5,M,-24.1,M,,'
    assert mod.nmea_checksum_ok(valid)
    assert not mod.nmea_checksum_ok(invalid)
    assert mod.nmea_checksum_ok(missing)
    assert mod.parse_nmea(valid)['sats'] == 12
    assert mod.parse_nmea(invalid) is None
    assert mod.parse_nmea(missing)['sats'] == 12

def test_safe_ride_file_rejects_traversal(tmp_path):
    original = mod.RIDES_DIR
    try:
        mod.RIDES_DIR = tmp_path
        photos = tmp_path / '20260705_120000' / 'photos'
        photos.mkdir(parents=True)
        photo = photos / 'photo_1.jpg'
        photo.write_bytes(b'jpeg')
        outside = tmp_path / 'secret.jpg'
        outside.write_bytes(b'secret')
        (photos / 'link.jpg').symlink_to(outside)

        assert mod.safe_ride_file('20260705_120000', 'photos', 'photo_1.jpg', mod.PHOTO_EXTENSIONS) == photo.resolve()
        assert mod.safe_ride_file('20260705_120000', 'photos', '..', mod.PHOTO_EXTENSIONS) is None
        assert mod.safe_ride_file('20260705_120000', 'photos', '../secret.jpg', mod.PHOTO_EXTENSIONS) is None
        assert mod.safe_ride_file('../etc', 'photos', 'photo_1.jpg', mod.PHOTO_EXTENSIONS) is None
        assert mod.safe_ride_file('20260705_120000', 'photos', 'notes.txt', mod.PHOTO_EXTENSIONS) is None
        assert mod.safe_ride_file('20260705_120000', 'photos', 'link.jpg', mod.PHOTO_EXTENSIONS) is None
    finally:
        mod.RIDES_DIR = original

def test_allocate_ride_id_avoids_existing_folder(tmp_path, monkeypatch):
    original = mod.RIDES_DIR
    try:
        mod.RIDES_DIR = tmp_path
        monkeypatch.setattr(mod, 'utc_id', lambda: '20260705_120000')
        (tmp_path / '20260705_120000').mkdir()
        assert mod.allocate_ride_id() == '20260705_120000_2'
    finally:
        mod.RIDES_DIR = original

def test_mark_interrupted_rides_records_event_without_deleting(tmp_path):
    original = mod.RIDES_DIR
    try:
        mod.RIDES_DIR = tmp_path
        ride_dir = tmp_path / '20260705_120000'
        ride_dir.mkdir()
        db = mod.init_db(ride_dir / 'ride.sqlite')
        db.execute('insert or replace into meta values(?,?)', ('started_at', '2026-07-05T12:00:00+00:00'))
        db.commit()
        db.close()

        mod.mark_interrupted_rides()

        db = sqlite3.connect(str(ride_dir / 'ride.sqlite'))
        meta = dict(db.execute('select key,value from meta').fetchall())
        events = db.execute('select type from events').fetchall()
        db.close()
        assert ride_dir.exists()
        assert (ride_dir / 'ride.sqlite').exists()
        assert meta.get('interrupted_at')
        assert ('ride_interrupted',) in events
        assert 'stopped_at' not in meta
    finally:
        mod.RIDES_DIR = original

def test_disk_has_space_respects_threshold(monkeypatch):
    original = mod.CONFIG.get('min_free_disk_mb')
    try:
        mod.CONFIG['min_free_disk_mb'] = 250
        monkeypatch.setattr(mod, 'disk_free_mb', lambda: 100)
        assert mod.disk_has_space() is False
        monkeypatch.setattr(mod, 'disk_free_mb', lambda: 400)
        assert mod.disk_has_space() is True
        monkeypatch.setattr(mod, 'disk_free_mb', lambda: None)
        assert mod.disk_has_space() is True
    finally:
        if original is None:
            mod.CONFIG.pop('min_free_disk_mb', None)
        else:
            mod.CONFIG['min_free_disk_mb'] = original

class FakePostHandler:
    def __init__(self, headers):
        self.headers = headers

def test_post_origin_allows_dashboard_and_rejects_cross_site():
    assert mod.post_origin_allowed(FakePostHandler({'Host': '192.168.4.1:8080'}))
    assert mod.post_origin_allowed(FakePostHandler({
        'Host': '192.168.4.1:8080',
        'Origin': 'http://192.168.4.1:8080'
    }))
    assert not mod.post_origin_allowed(FakePostHandler({
        'Host': '192.168.4.1:8080',
        'Origin': 'http://evil.example'
    }))
    assert not mod.post_origin_allowed(FakePostHandler({
        'Host': '192.168.4.1:8080',
        'Referer': 'http://evil.example/attack'
    }))

def test_http_photo_and_cross_origin_post(tmp_path):
    original = mod.RIDES_DIR
    server = None
    thread = None
    try:
        mod.RIDES_DIR = tmp_path
        ride_dir = tmp_path / '20260705_120000'
        photos = ride_dir / 'photos'
        photos.mkdir(parents=True)
        (photos / 'photo_1.jpg').write_bytes(b'jpeg-bytes')
        (photos / 'notes.txt').write_text('nope')

        server = mod.ThreadingHTTPServer(('127.0.0.1', 0), mod.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address
        conn = HTTPConnection(host, port, timeout=5)

        conn.request('GET', '/ride/20260705_120000/photos/photo_1.jpg')
        response = conn.getresponse()
        body = response.read()
        assert response.status == 200
        assert body == b'jpeg-bytes'

        conn.request('GET', '/ride/20260705_120000/photos/notes.txt')
        response = conn.getresponse()
        response.read()
        assert response.status == 404

        conn.request('GET', '/ride/20260705_120000/photos/..')
        response = conn.getresponse()
        response.read()
        assert response.status == 404

        conn.request('POST', '/api/stop', headers={'Origin': 'http://evil.example'})
        response = conn.getresponse()
        response.read()
        assert response.status == 403

        conn.request('POST', '/api/stop', headers={'Origin': f'http://{host}:{port}'})
        response = conn.getresponse()
        response.read()
        assert response.status == 303
        conn.close()
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=2)
        mod.RIDES_DIR = original
        if mod.STATE.ride_id:
            mod.stop_ride('test cleanup')
