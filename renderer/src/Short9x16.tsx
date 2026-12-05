import {createTikTokStyleCaptions} from '@remotion/captions';
import {useMemo} from 'react';
import {
  AbsoluteFill, Audio, Easing, Img, OffthreadVideo, Sequence, interpolate, staticFile,
  useCurrentFrame, useVideoConfig,
} from 'remotion';
import {SceneIllustration, type Illustration} from './SceneIllustration';
import {EditorialShort} from './EditorialShort';
import {EditorialMotion} from './EditorialMotion';

type Word = {text: string; start: number; end: number; scene?: number};
type Shot = {from: number; to: number; asset: string | null; kind: string; motion: number;
  sourceLabel?: string | null};
type Scene = {from: number; to: number; label: string; shots: Shot[];
  chapter?: number | null; illustration?: Illustration | null;
  visualMode?: 'graphics' | 'footage';
  accent?: {kind: 'title' | 'date' | 'stat' | 'steps' | 'compare' | 'document' | 'key_message';
    heading: string; value: string; detail: string; rows: string[]; evidence: string;
    source?: string | null; inFrame: number; outFrame: number; rowFrames?: number[]}};
export type Timeline = {
  width: number;
  height: number;
  frames: number;
  lang: 'uz' | 'ru';
  hook: string;
  title: string;
  agency: string;
  cta: string;
  source: string;
  sourceUrl?: string | null;
  badge: string;
  audio: string;
  endAt: number;
  layout?: 'classic' | 'editorial' | 'editorial_motion_v1';
  footageLeads?: boolean;
  showOpeningTitle?: boolean;
  fonts?: Record<string, string>;
  organization?: {name: string; asset?: string; demo_mark?: boolean} | null;
  scenes: Scene[];
  words: Word[];
  captionPages?: {start: number; end: number; words: Word[]}[];
  colors: {navy: string; paper: string; accent: string};
  font: string;
  captionScale: number;
  captionOverrides?: Record<string, number>;
  showSteps: boolean;
  chapterCount?: number;
};

const easing = Easing.bezier(.2, .6, .24, 1);
const clamp = {extrapolateLeft: 'clamp' as const, extrapolateRight: 'clamp' as const};

const Artwork = ({colors, scene, motion}: {
  colors: Timeline['colors']; scene: number; motion: number;
}) => {
  const frame = useCurrentFrame();
  const {durationInFrames} = useVideoConfig();
  const shift = interpolate(frame, [0, Math.max(1, durationInFrames - 1)], [0, 36 * motion], clamp);
  return <AbsoluteFill style={{overflow: 'hidden', background: colors.navy}}>
    <AbsoluteFill style={{
      background: `radial-gradient(ellipse at ${scene % 2 ? '24%' : '77%'} 42%, #224c60 0%, transparent 64%), linear-gradient(150deg, #112d48, ${colors.navy} 68%)`,
    }}/>
    <div style={{
      position: 'absolute', width: '94%', aspectRatio: 1, top: scene % 2 ? '32%' : '19%',
      left: scene % 2 ? '-51%' : '54%', border: '1px solid rgba(151,216,212,.27)',
      borderRadius: '50%', transform: `translate(${shift}px,${shift * .7}px)`,
      boxShadow: '0 0 0 42px rgba(147,216,210,.045), 0 0 0 86px rgba(147,216,210,.028)',
    }}/>
    <div style={{
      position: 'absolute', inset: '0 0 0 0', opacity: .16,
      backgroundImage: 'linear-gradient(0deg, transparent 96%, rgba(216,242,242,.10) 98%)',
      backgroundSize: '100% 66px',
    }}/>
  </AbsoluteFill>;
};

const FootageClip = ({shot}: {shot: Shot}) => {
  const frame = useCurrentFrame();
  const zoom = interpolate(frame, [0, Math.max(1, shot.to - shot.from - 1)],
    shot.motion < 0 ? [1.07, 1.02] : [1.01, 1.01 + shot.motion * .07], clamp);
  const style = {width: '100%', height: '100%', objectFit: 'cover' as const,
    transform: `scale(${zoom})`};
  const src = staticFile(shot.asset ?? '');
  return <AbsoluteFill style={{overflow: 'hidden'}}>
    {shot.kind === 'photo' ? <Img src={src} style={style}/> :
      <OffthreadVideo src={src} muted endAt={shot.to - shot.from} style={style}/>}
    <AbsoluteFill style={{background: 'linear-gradient(180deg,#07182da3,transparent 34%,#06192b91)'}}/>
  </AbsoluteFill>;
};

const KineticText = ({label, heading = false, accent, width}: {
  label: string; heading?: boolean; accent: string; width: number;
}) => {
  const frame = useCurrentFrame();
  const words = label.split(' ');
  const size = heading ? Math.min(102, Math.max(66, 151 - label.length * 1.95)) : 84;
  const scale = Math.max(.58, Math.min(1, width / 1080));
  return <div style={{fontWeight: 700, fontSize: size * scale,
    lineHeight: 1.01, letterSpacing: '-.035em', maxWidth: '100%', textWrap: 'balance'}}>
    {words.map((word, index) => {
      const appear = interpolate(frame, [index * 2 - 2, index * 2 + 8], [0, 1], {...clamp, easing});
      return <span key={`${word}-${index}`} style={{display: 'inline-block', marginRight: '.2em',
        color: index === words.length - 1 ? accent : 'inherit',
        opacity: appear, whiteSpace: 'nowrap', translate: `0 ${(1 - appear) * 17}px`}}>{word}</span>;
    })}
  </div>;
};

const readableOverMedia = (scene: Scene) => scene.shots.some(shot => shot.asset)
  ? {background: 'rgba(7,24,45,.88)', padding: '20px 26px', borderRadius: 12,
    width: 'fit-content', maxWidth: '100%'}
  : {};

const HookTitle = ({video, scene}: {video: Timeline; scene: Scene}) =>
  <AbsoluteFill style={{justifyContent: 'center', padding: '0 11%', paddingTop: '7%'}}>
    <div style={{maxWidth: '95%', position: 'relative', ...readableOverMedia(scene)}}>
      <div style={{width: 72, height: 5, background: video.colors.accent, marginBottom: 30}}/>
      <KineticText label={video.hook || scene.label} heading accent={video.colors.accent}
        width={video.width}/>
    </div>
  </AbsoluteFill>;

const AIBadge = ({video}: {video: Timeline}) =>
  <div style={{position: 'absolute', top: '10%', left: '11%', maxWidth: '76%', color: video.colors.paper,
    padding: '9px 16px', background: '#07182cd9', border: '1px solid #d4e9eb78',
    borderRadius: 8, fontSize: Math.min(27, video.width * .027), fontWeight: 400}}>
    {video.badge}
  </div>;

const LowerThird = ({video}: {video: Timeline}) =>
  <div style={{position: 'absolute', left: '11%', top: '17%', fontSize: Math.min(37, video.width * .036),
    color: video.colors.paper, fontWeight: 700, letterSpacing: '-.015em', opacity: .92}}>
    {video.agency}
  </div>;

const Captions = ({video}: {video: Timeline}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const time = frame / fps * 1000;
  const pages = useMemo(() => video.captionPages?.map(page => ({
    startMs: page.start * 1000, durationMs: (page.end - page.start) * 1000,
    tokens: page.words.map((word, index) => ({text: (index ? ' ' : '') + word.text,
      fromMs: word.start * 1000, toMs: word.end * 1000})),
  })) ?? createTikTokStyleCaptions({
    captions: video.words.map((word, index) => ({
      text: (index ? ' ' : '') + word.text, startMs: word.start * 1000,
      endMs: word.end * 1000, timestampMs: word.start * 1000, confidence: null,
    })),
    combineTokensWithinMilliseconds: 1350,
    breakOnSilenceAfterMilliseconds: 550,
  }).pages, [video.captionPages, video.words]);
  const current = pages.find(page => time >= page.startMs && time < page.startMs + page.durationMs);
  if (!current || frame >= video.endAt) return null;
  const index = video.scenes.findIndex(scene => frame >= scene.from && frame < scene.to) + 1;
  const captionScale = video.captionOverrides?.[String(index)] ?? video.captionScale;
  const vertical = video.height / video.width > 1.3;
  if (video.layout === 'editorial') return <div style={{position: 'absolute', left: '8%',
    right: vertical ? '14%' : '53%', top: vertical ? '77%' : '57%',
    color: video.colors.navy, fontSize: Math.min(55, video.width * (vertical ? .049 : .025)) * captionScale,
    lineHeight: 1.24, fontWeight: 600, overflowWrap: 'anywhere'}}>
    {current.tokens.map(token => token.text).join('')}
  </div>;
  return <div style={{position: 'absolute', left: '11%', width: '74%',
    bottom: video.height / video.width > 1.3 ? '22%' : '14%',
    color: video.colors.paper, fontWeight: 700, fontSize: Math.min(47, video.width * .045) * captionScale,
    overflowWrap: 'anywhere', textWrap: 'balance',
    lineHeight: 1.24, letterSpacing: '-.02em', textShadow: '0 2px 8px #000b'}}>
    <span style={{background: '#071a2ce8', padding: '7px 12px', borderRadius: 7,
      boxDecorationBreak: 'clone', WebkitBoxDecorationBreak: 'clone'}}>
      {current.tokens.map(token => <span key={`${token.fromMs}-${token.text}`}
        style={{color: time >= token.fromMs && time < token.toMs ? video.colors.accent : 'inherit'}}>
        {token.text}
      </span>)}
    </span>
  </div>;
};

const EndCard = ({video}: {video: Timeline}) =>
  <AbsoluteFill style={{justifyContent: 'center', padding: '0 11%', paddingBottom: '6%'}}>
    <div style={{width: 64, height: 5, background: video.colors.accent, marginBottom: 28}}/>
    <div style={{fontSize: Math.min(85, video.width * .081), lineHeight: 1.05,
      fontWeight: 700, letterSpacing: '-.035em', maxWidth: '94%', textWrap: 'balance'}}>
      {video.cta}
    </div>
    {video.source && <div style={{fontSize: Math.min(36, video.width * .033), marginTop: 34,
      color: video.colors.accent, fontWeight: 400}}>{video.source}</div>}
  </AbsoluteFill>;

const FallbackIllustration = ({scene, accent}: {scene: Scene; accent: string}) => {
  const frame = useCurrentFrame() + scene.from;
  const active = scene.shots.find(shot => shot.from <= frame && frame < shot.to);
  return active && !active.asset ? <SceneIllustration illustration={scene.illustration} accent={accent}/> : null;
};

export const Short9x16 = (video: Timeline) => video.layout === 'editorial_motion_v1' ?
  <EditorialMotion timeline={video}/> : video.layout === 'editorial' ?
  <EditorialShort video={video} captions={<Captions video={video}/>}/> :
  <AbsoluteFill style={{background: video.colors.navy, color: video.colors.paper,
    fontFamily: `"${video.font}", "Noto Sans", sans-serif`}}>
    {video.audio && <Audio src={staticFile(video.audio)}/>}
    {video.scenes.map((scene, index) => <Sequence key={index} from={scene.from}
      durationInFrames={scene.to - scene.from} name={scene.label}>
      {scene.shots.map(shot => <Sequence key={shot.from} from={shot.from - scene.from}
        durationInFrames={shot.to - shot.from}>
        {shot.asset ? <FootageClip shot={shot}/> :
          <Artwork colors={video.colors} scene={index} motion={shot.motion}/>}
      </Sequence>)}
      <FallbackIllustration scene={scene} accent={video.colors.accent}/>
      {index === 0 && <Sequence durationInFrames={Math.min(60, scene.to - scene.from)}>
        <HookTitle video={video} scene={scene}/>
      </Sequence>}
      <Sequence from={index ? 0 : Math.min(60, scene.to - scene.from)} layout="none">
        <div style={{position: 'absolute', left: '11%', right: '14%', top: '46%'}}>
          <div style={readableOverMedia(scene)}>
          {video.showSteps && (scene.chapter || video.chapterCount === undefined) && <div style={{fontSize: Math.min(29, video.width * .029),
            color: video.colors.accent, marginBottom: 18, fontWeight: 400}}>
            {scene.chapter ?? index + 1}/{video.chapterCount || video.scenes.length}
          </div>}
          <KineticText label={scene.label} accent={video.colors.accent} width={video.width}/>
          </div>
        </div>
      </Sequence>
    </Sequence>)}
    <Captions video={video}/>
    <Sequence from={video.endAt} durationInFrames={video.frames - video.endAt}>
      <Artwork colors={video.colors} scene={0} motion={.5}/>
      <EndCard video={video}/>
    </Sequence>
    <LowerThird video={video}/>
    <AIBadge video={video}/>
  </AbsoluteFill>;
