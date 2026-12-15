import json, subprocess, tempfile, shutil, unittest
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import patch

from cmnc_camera_service import main as camera

@unittest.skipUnless(shutil.which("ffmpeg"), "native FFmpeg required")
class NativeHlsTests(unittest.TestCase):
    def test_timestamps_and_worker_restart_continuity(self):
        with tempfile.TemporaryDirectory(prefix='cmnc-hls-check-') as folder:
            stream=camera.SharedCameraStream(id='test',key='test',rtsp_url='rtsp://unused.invalid',quality='sub',hls_dir=Path(folder),created_at=datetime.now(timezone.utc))
            seen=set()
            for generation in range(4):
                stream.generation=generation
                original=camera.build_ffmpeg_command(stream)
                tail=original[original.index('-i')+2:]
                tail=[('1:a:0' if arg=='0:a:0?' else arg) for arg in tail]
                prefix=['ffmpeg','-hide_banner','-loglevel','warning','-f','lavfi','-i',r'testsrc2=size=320x180:rate=25:duration=2,setpts=PTS+if(gte(N\,25)\,3600/TB\,0)',
                        '-f','lavfi','-i','sine=frequency=440:sample_rate=48000:duration=2']
                result=subprocess.run(prefix+tail,capture_output=True,text=True,timeout=20)
                assert result.returncode==0,result.stderr
                assert 'Non-monotonic' not in result.stderr,result.stderr
                playlist=Path(folder,'index.m3u8').read_text()
                durations=[float(line.split(':')[1].rstrip(',')) for line in playlist.splitlines() if line.startswith('#EXTINF:')]
                assert max(durations)<5,durations
                created={p.name for p in Path(folder).glob(f'segment_{generation:08d}_*.ts')}
                assert created and not(seen&created)
                seen.update(created)
            assert '#EXT-X-DISCONTINUITY' in playlist

    def test_fractional_segment_time(self):
        with tempfile.TemporaryDirectory(prefix="cmnc-fractional-hls-") as folder:
            stream = camera.SharedCameraStream(
                id="test",
                key="test",
                rtsp_url="rtsp://unused.invalid",
                quality="sub",
                hls_dir=Path(folder),
                created_at=datetime.now(timezone.utc),
            )
            with patch.dict("os.environ", {"CMNC_CAMERA_HLS_TIME_SECONDS": "0.5"}):
                settings = type(camera.settings)(video_mode="h264", audio_mode="none", transcode_fps=25)
            with patch.object(camera, "settings", settings):
                command = camera.build_ffmpeg_command(stream)

            self.assertEqual(command[command.index("-hls_time") + 1], "0.5")
            self.assertEqual(command[command.index("-g") + 1], "13")
            source = [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                "-i", "testsrc2=size=160x90:rate=25:duration=4",
            ]
            result = subprocess.run(
                source + command[command.index("-i") + 2:],
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            playlist = (Path(folder) / "index.m3u8").read_text()
            durations = [
                float(line.removeprefix("#EXTINF:").split(",")[0])
                for line in playlist.splitlines()
                if line.startswith("#EXTINF:")
            ]
            self.assertGreaterEqual(len(durations), 5, playlist)
            self.assertIn("#EXT-X-TARGETDURATION:1", playlist)
            self.assertTrue(all(0.44 <= duration <= 0.56 for duration in durations), durations)
