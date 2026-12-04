import type {ReactNode} from 'react';
import {AbsoluteFill, Audio, Img, OffthreadVideo, Sequence, staticFile, useCurrentFrame} from 'remotion';
import {SceneIllustration} from './SceneIllustration';
import type {Timeline} from './Short9x16';

const WovenRule = ({accent}: {accent: string}) =>
  <div aria-hidden style={{display: 'flex', alignItems: 'center', gap: 13, height: 28}}>
    <div style={{height: 2, backgroundColor: accent, flex: 1}}/>
    {[10, 18, 10].map((size, index) => <div key={index} style={{
      width: size, height: size, flexShrink: 0, transform: 'rotate(45deg)',
      backgroundColor: index === 1 ? '#A26742' : accent,
    }}/>)}
  </div>;

const Heading = ({text, width, vertical}: {text: string; width: number; vertical: boolean}) =>
  <div style={{fontFamily: '"Noto Serif", Georgia, serif', fontWeight: 650, fontSize: Math.min(
    vertical ? 94 : 91, width * (vertical ? .081 : .054),
  ), letterSpacing: '-.045em', lineHeight: 1.08, textWrap: 'balance', overflowWrap: 'anywhere'}}>
    {text}
  </div>;

const MediaWindow = ({scene, video, vertical}: {
  scene: Timeline['scenes'][number]; video: Timeline; vertical: boolean;
}) => {
  const frame = useCurrentFrame() + scene.from;
  const shot = scene.shots.find(item => item.from <= frame && frame < item.to);
  const bounds = vertical ? {left: '8%', right: '13%', top: '29.5%', bottom: '25%'}
    : {left: '51%', right: '8%', top: '19%', bottom: '19%'};

  return <div style={{position: 'absolute', ...bounds, overflow: 'hidden',
    backgroundColor: '#E7DFD0'}}>
    {shot?.asset && <Sequence from={shot.from - scene.from} durationInFrames={shot.to - shot.from}>
      {shot.kind === 'photo' ? <Img src={staticFile(shot.asset)}
        style={{width: '100%', height: '100%', objectFit: 'cover'}}/> :
        <OffthreadVideo src={staticFile(shot.asset)} muted endAt={shot.to - shot.from}
          style={{width: '100%', height: '100%', objectFit: 'cover'}}/>}
    </Sequence>}
    {!shot?.asset && <>
      <div style={{position: 'absolute', inset: '10%', border: '2px solid #BAA890'}}/>
      <div style={{position: 'absolute', left: '16%', right: '16%', bottom: '16%'}}>
        <WovenRule accent={video.colors.accent}/>
      </div>
      <div style={{position: 'absolute', inset: '2% -1% -42% -28%'}}>
        <SceneIllustration illustration={scene.illustration} accent={video.colors.accent}/>
      </div>
    </>}
  </div>;
};

export const EditorialShort = ({video, captions}: {video: Timeline; captions: ReactNode}) => {
  const vertical = video.height / video.width > 1.3;
  const nameSize = Math.min(31, video.width * (vertical ? .029 : .026));
  return <AbsoluteFill style={{background: video.colors.paper, color: video.colors.navy,
    fontFamily: '"Noto Sans", Arial, sans-serif'}}>
    {video.audio && <Audio src={staticFile(video.audio)}/>}
    {video.scenes.map((scene, index) => <Sequence key={scene.from} from={scene.from}
      durationInFrames={scene.to - scene.from} name={scene.label}>
      <div style={{position: 'absolute', left: '8%', top: vertical ? '14%' : '27%',
        right: vertical ? '14%' : '53%'}}>
        <Heading text={index ? scene.label : video.hook || scene.label} width={video.width}
          vertical={vertical}/>
      </div>
      <MediaWindow scene={scene} video={video} vertical={vertical}/>
    </Sequence>)}
    <Sequence from={video.endAt} durationInFrames={video.frames - video.endAt}>
      <AbsoluteFill style={{justifyContent: 'center', padding: '0 14% 8% 8%'}}>
        <div style={{width: '32%', marginBottom: 36}}><WovenRule accent={video.colors.accent}/></div>
        <Heading text={video.cta} width={video.width} vertical={vertical}/>
        {video.source && <div style={{fontSize: nameSize, marginTop: 36, color: video.colors.accent}}>
          {video.source}
        </div>}
      </AbsoluteFill>
    </Sequence>
    {captions}
    <div style={{position: 'absolute', top: vertical ? '5.2%' : '4.4%', left: '8%',
      right: vertical ? '13%' : '8%', fontSize: nameSize, fontWeight: 700}}>
      {video.agency}
      <WovenRule accent={video.colors.accent}/>
    </div>
    <div style={{position: 'absolute', bottom: vertical ? '9.4%' : '7.6%', left: '8%',
      right: '15%', fontSize: Math.min(24, video.width * .0225), color: video.colors.accent}}>
      {video.badge}
    </div>
  </AbsoluteFill>;
};
