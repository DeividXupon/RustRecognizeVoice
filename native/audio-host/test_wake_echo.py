#!/usr/bin/env python3
"""Local synthetic echo test through production AEC and the actual ONNX model.

No hardware or network. Does not establish acoustic performance on speakers.
The report explicitly distinguishes a detected wakeword from a high score.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import wave

import numpy as np
from openwakeword.model import Model


def main():
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--recording', type=Path,
                        default=root/'data/xupon/sample_20261119T194304530660_4b7320b4.wav')
    parser.add_argument('--model', type=Path, default=root/'models/xupon.onnx')
    parser.add_argument('--binary', type=Path,
                        default=root/'native/audio-host/target/release/xupon-audio-host')
    parser.add_argument('--output', type=Path, default=root/'.runtime/audio-host/fixtures')
    parser.add_argument('--threshold', type=float, default=.80)
    args = parser.parse_args()
    with wave.open(str(args.recording)) as source:
        assert (source.getframerate(), source.getnchannels(), source.getsampwidth()) == (16000,1,2)
        wake=np.frombuffer(source.readframes(source.getnframes()),dtype='<i2').astype(float)/32768.0
    rate=16000
    warmup=20*rate
    end=warmup+len(wake)+2*rate
    random=np.random.default_rng(42)
    far=random.uniform(-.3,.3,end)
    far_wake=far.copy()
    far_wake[warmup:]=0
    far_wake[warmup:warmup+len(wake)]=wake
    delay=800
    echo=lambda audio: np.pad(audio,(delay,0))[:end]*.55
    far_near=far.copy()
    far_near[warmup:]*=.1
    near_mic=echo(far_near)
    near_mic[warmup+delay:warmup+delay+len(wake)]+=wake*.55
    args.output.mkdir(parents=True,exist_ok=True)
    encode=lambda audio: np.clip(np.rint(audio*32767),-32768,32767).astype('<i2')
    model=Model(wakeword_models=[str(args.model)],inference_framework='onnx',
                melspec_model_path=str(args.model.parent/'melspectrogram.onnx'),
                embedding_model_path=str(args.model.parent/'embedding_model.onnx'))
    def scores(audio):
        model.reset()
        pcm=encode(np.pad(audio,(rate,rate)))
        pcm=np.pad(pcm,(0,(-len(pcm))%1280))
        result=[float(next(iter(model.predict(pcm[i:i+1280]).values())))
                for i in range(0,len(pcm),1280)]
        run=max((min(result[i:i+3]) for i in range(len(result)-2)),default=0)
        return {'peak':max(result),'three_frame_min_peak':run,'activated_at_threshold':run>=args.threshold,'activated_at_0_97':run>=.97}
    results={}
    outputs={}
    for name,reference,microphone in [('echo_only',far_wake,echo(far_wake)),
                                       ('double_talk',far_near,near_mic)]:
        paths=[args.output/f'{name}_{suffix}.pcm' for suffix in ('far','mic','cleaned')]
        paths[0].write_bytes(encode(reference).tobytes())
        paths[1].write_bytes(encode(microphone).tobytes())
        subprocess.run([str(args.binary),'--aec-fixture',*(str(p) for p in paths),'50'],
                       check=True,capture_output=True)
        output=np.fromfile(paths[2],dtype='<i2').astype(float)/32768
        outputs[name]=output
        section=slice(warmup-rate,None)
        results[name]={'before':scores(microphone[section]),'after':scores(output[section])}
    region=slice(warmup,warmup+len(wake)+delay)
    power=lambda a:float(np.mean(a*a))
    results['echo_only']['reduction_db']=10*np.log10(power(echo(far_wake)[region])/
                                                     max(power(outputs['echo_only'][region]),1e-12))
    baseline=scores(np.pad(wake*.55,(delay,0)))
    report={'synthetic_only':True,'threshold':args.threshold,'confirm_frames':3,'sample_rate':rate,'echo_delay_ms':50,'echo_gain':.55,
            'warmup_seconds':20,'recording':args.recording.name,
            'recording_sha256':hashlib.sha256(args.recording.read_bytes()).hexdigest(),
            'unprocessed_wake':baseline,'cases':results,
            'near_end_fixture_gain':.55,
            'limitation':None if results['double_talk']['after']['activated_at_threshold'] else
                'Double-talk does not trigger the configured gate after AEC; recognition '
                'during overlapping speech remains unconfirmed. Check the before-AEC '
                'score separately: the interfering signal can also mask the keyword.'}
    path=args.output/'wake-echo-report.json'
    path.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))
    assert results['echo_only']['reduction_db']>10
    assert results['echo_only']['after']['peak']<results['echo_only']['before']['peak']


if __name__=='__main__': main()
