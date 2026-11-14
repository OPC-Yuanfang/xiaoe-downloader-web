import argparse
import json
import math
import pathlib
import re
import subprocess


parser = argparse.ArgumentParser()
parser.add_argument('video')
parser.add_argument('report')
parser.add_argument('--expected-duration', type=float, default=7430.548)
args = parser.parse_args()
video = pathlib.Path(args.video)

probe = subprocess.run(
    ['ffprobe', '-v', 'error', '-show_entries',
     'stream=index,codec_type,codec_name,time_base,start_time,duration,nb_frames,avg_frame_rate,sample_rate,channels,width,height:format=start_time,duration,size',
     '-of', 'json', str(video)], capture_output=True, text=True, check=True,
)
metadata = json.loads(probe.stdout)
duration = float(metadata['format']['duration'])
stream_types = {int(s['index']): s['codec_type'] for s in metadata['streams']}
process = subprocess.Popen(
    ['ffprobe', '-v', 'error', '-show_packets', '-show_entries',
     'packet=stream_index,pts_time,dts_time,duration_time',
     '-of', 'compact=p=0:nk=0', str(video)],
    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
)
stats = {}


def number(value, default=None):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (ValueError, TypeError):
        return default


for line in process.stdout:
    fields = dict(item.split('=', 1) for item in line.strip().split('|') if '=' in item)
    if 'stream_index' not in fields:
        continue
    idx = int(fields['stream_index'])
    s = stats.setdefault(idx, {
        'packet_count': 0, 'missing_pts': 0, 'missing_dts': 0,
        'dts_regressions': 0, 'dts_duplicates': 0,
        'points': [], 'previous_dts': None,
    })
    s['packet_count'] += 1
    pts = number(fields.get('pts_time'))
    dts = number(fields.get('dts_time'))
    packet_duration = number(fields.get('duration_time'), 0)
    if pts is None:
        s['missing_pts'] += 1
    else:
        s['points'].append((pts, packet_duration))
    if dts is None:
        s['missing_dts'] += 1
    else:
        if s['previous_dts'] is not None:
            delta = dts - s['previous_dts']
            s['dts_regressions'] += int(delta < -1e-9)
            s['dts_duplicates'] += int(abs(delta) <= 1e-9)
        s['previous_dts'] = dts

probe_error = process.stderr.read()
packet_probe_exit = process.wait()
summary = []
for idx, s in stats.items():
    points = sorted(s.pop('points'))
    s.pop('previous_dts')
    gaps = [(points[i][0] - points[i - 1][0] - points[i - 1][1], points[i][0])
            for i in range(1, len(points))]
    max_gap = max(gaps, default=(0, 0))
    min_gap = min(gaps, default=(0, 0))
    threshold = 0.05 if stream_types.get(idx) == 'audio' else 0.5
    summary.append({
        'stream_index': idx, 'type': stream_types.get(idx), **s,
        'first_pts_seconds': points[0][0],
        'last_packet_end_seconds': max(p + d for p, d in points),
        'max_packet_duration_seconds': max(d for _, d in points),
        'max_coverage_gap_seconds': max_gap[0],
        'max_gap_at_seconds': max_gap[1],
        'max_overlap_seconds': max(0, -min_gap[0]),
        'coverage_gap_threshold_seconds': threshold,
        'gaps_exceeding_threshold': sum(1 for g, _ in gaps if g > threshold),
    })

windows = []
for start in [0, duration * 0.25, duration * 0.5, duration * 0.75, max(0, duration - 10)]:
    result = subprocess.run(
        ['ffmpeg', '-hide_banner', '-nostdin', '-loglevel', 'info',
         '-ss', str(start), '-i', str(video), '-t', '8', '-vn', '-sn', '-dn',
         '-af', 'volumedetect', '-f', 'null', '-'],
        capture_output=True, text=True, timeout=60,
    )
    mean = re.search(r'mean_volume:\s*([-\w.]+) dB', result.stderr)
    peak = re.search(r'max_volume:\s*([-\w.]+) dB', result.stderr)
    counts = re.findall(r'n_samples:\s*(\d+)', result.stderr)
    windows.append({
        'start_seconds': round(start, 3), 'requested_duration_seconds': 8,
        'decode_exit_code': result.returncode,
        'audio_samples': int(counts[-1]) if counts else None,
        'mean_volume_dbfs': number(mean.group(1)) if mean else None,
        'peak_volume_dbfs': number(peak.group(1)) if peak else None,
    })

v = next(s for s in summary if s['type'] == 'video')
a = next(s for s in summary if s['type'] == 'audio')
report = {
    'file': str(video), 'metadata': metadata,
    'expected_playlist_duration_seconds': args.expected_duration,
    'file_duration_seconds': duration,
    'duration_difference_seconds': round(duration - args.expected_duration, 9),
    'packet_probe_exit_code': packet_probe_exit,
    'packet_probe_stderr': probe_error[:2000],
    'timeline': summary,
    'audio_minus_video_start_seconds': round(a['first_pts_seconds'] - v['first_pts_seconds'], 9),
    'audio_minus_video_end_seconds': round(a['last_packet_end_seconds'] - v['last_packet_end_seconds'], 9),
    'audio_windows': windows,
    'scope': 'Checks container duration, media packet timestamps and short-window audio signal. Does not independently establish semantic or lip synchronization in the original recording.',
}
pathlib.Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
print(json.dumps(report, ensure_ascii=False))
