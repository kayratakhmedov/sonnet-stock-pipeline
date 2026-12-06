import {useEffect,useState} from 'react';
import {
  AbsoluteFill, Audio, Img, OffthreadVideo, Sequence, continueRender, delayRender, interpolate,
  staticFile, useCurrentFrame,
} from 'remotion';
import tokens from '../../design/design-tokens.json';
import type {Timeline} from './Short9x16';

type Accent = NonNullable<Timeline['scenes'][number]['accent']>;
const {video, color} = tokens;
const safe = video.safe_zone_reference_px;
const font = video.font_px_ranges;
const midpoint = (range: number[]) => (range[0] + range[1]) / 2;
const scrim = '#101D2Beb';

const FontBarrier = ({fonts}: {fonts: Timeline['fonts']}) => {
  const [handle] = useState(() => delayRender('Local MediaGrid fonts'));
  useEffect(() => {
    Promise.all(Object.entries(fonts ?? {}).map(async ([name,file]) => {
      const face = await new FontFace(name, 'url(' + JSON.stringify(staticFile(file)) + ')',
        {weight:'100 900'}).load();
      document.fonts.add(face);
    })).then(() => continueRender(handle)).catch((error: Error) => {
      // Remotion reports a failed font load instead of silently substituting one.
      import('remotion').then(({cancelRender}) => cancelRender(error));
    });
  }, [fonts, handle]);
  return null;
};

const Plate = ({accent, scale}: {accent: Accent; scale: number}) => {
  const frame = useCurrentFrame();
  const dark = ['title', 'key_message'].includes(accent.kind);
  const fg = dark ? color.paper : color.navy;
  const rule = dark ? color.nav_active_underline : color.primary;
  const source = accent.source ? new URL(accent.source).hostname : '';
  const large = Math.min(font.headline[1], Math.max(font.headline[0], 98 - accent.heading.length * 0.38));
  return <AbsoluteFill style={{background: dark ? color.navy : color.paper, color:fg, justifyContent:'center',
    paddingLeft: safe.left * scale, paddingRight: (1080 - safe.right) * scale, paddingBottom: 170 * scale}}>
    <div style={{opacity:interpolate(frame,[0,6],[0,1],{extrapolateRight:'clamp'})}}>
      <div style={{height:5*scale,width:66*scale,background:rule,marginBottom:24*scale}}/>
      <div style={{fontSize:large*scale,lineHeight:1.08,fontWeight:700,textWrap:'balance'}}>{accent.heading}</div>
      {accent.value && <div style={{fontSize:midpoint(font.stat)*scale,fontWeight:700,marginTop:24*scale,
        lineHeight:1,overflowWrap:'anywhere'}}>{accent.value}</div>}
      {accent.detail && <div style={{fontSize:font.secondary[0]*scale,marginTop:24*scale,lineHeight:1.13}}>{accent.detail}</div>}
      {accent.kind === 'document' && <div style={{fontSize:font.secondary[0]*scale,marginTop:32*scale,lineHeight:1.16,
        borderLeft:'4px solid '+rule,paddingLeft:24*scale}}>{accent.evidence}</div>}
      {accent.rows.map((row,index) => <div key={index} style={{display:'flex',gap:20*scale,
        opacity:['steps','compare'].includes(accent.kind) && frame < (accent.rowFrames?.[index] ?? 0) ? 0 : 1,
        borderTop:'1px solid '+(dark?rule:color.line),marginTop:16*scale,paddingTop:16*scale,
        fontSize:font.secondary[0]*scale,lineHeight:1.13}}>
        {accent.kind === 'steps' && <b style={{color:rule}}>{index+1}</b>}{row}
      </div>)}
      {source && <div style={{fontSize:32*scale,marginTop:28*scale,color:dark?rule:color.muted}}>{source}</div>}
    </div>
  </AbsoluteFill>;
};

type Shot = Timeline['scenes'][number]['shots'][number];

// Subtle camera move per shot: push in, pull out, drift or hold still, varied from shot to shot
// and never on every shot. Photos always move a little so a still never reads as a frozen video.
const Moving = ({shot, children}: {shot: Shot; children: React.ReactNode}) => {
  const frame = useCurrentFrame();
  const length = Math.max(1, shot.to - shot.from - 1);
  const motion = shot.kind === 'photo' && !shot.motion ? .6 : shot.motion;
  const reach = shot.kind === 'photo' ? .07 : .035;
  const progress = interpolate(frame, [0, length], [0, 1], {extrapolateLeft:'clamp',extrapolateRight:'clamp'});
  const zoom = motion >= 0 ? 1 + reach * Math.abs(motion) * progress : 1 + reach * Math.abs(motion) * (1 - progress);
  const drift = Math.abs(motion) < .5 ? (motion || 0) * 40 * (progress - .5) : 0;
  return <AbsoluteFill style={{transform:`scale(${zoom}) translateX(${drift}px)`}}>{children}</AbsoluteFill>;
};

const Footage = ({scene, scale, heading}: {scene:Timeline['scenes'][number]; scale: number; heading: string}) =>
  <AbsoluteFill style={{background:color.documentary_dark, overflow:'hidden'}}>
    {scene.shots.map(shot => {
      const length = shot.to - shot.from;
      if (!shot.asset) {
        // No usable picture for this stretch: show the scene's line as a typographic card rather
        // than an empty dark frame. Planned graphics scenes draw their own accent instead.
        if (scene.visualMode === 'graphics' && scene.accent) return null;
        return <Sequence key={shot.from} from={shot.from-scene.from} durationInFrames={length}>
          <Plate scale={scale} accent={{kind:'title',heading,value:'',detail:'',rows:[],evidence:'',
            inFrame:0,outFrame:length}}/>
        </Sequence>;
      }
      const props = {src:staticFile(shot.asset),style:{width:'100%',height:'100%',objectFit:'cover' as const}};
      return <Sequence key={shot.from} from={shot.from-scene.from} durationInFrames={length}>
        <Moving shot={shot}>
          {shot.kind==='photo' ? <Img {...props}/> : <OffthreadVideo {...props} muted endAt={length}/>}
        </Moving>
      </Sequence>;
    })}
  </AbsoluteFill>;

// A headline or tag that rises in over 200 ms and fades out at the end of its time on screen.
const Reveal = ({length, children}: {length: number; children: React.ReactNode}) => {
  const frame = useCurrentFrame();
  const opacity = interpolate(frame, [0, 6, length - 6, length], [0, 1, 1, 0],
    {extrapolateLeft:'clamp',extrapolateRight:'clamp'});
  const rise = interpolate(frame, [0, 6], [18, 0], {extrapolateLeft:'clamp',extrapolateRight:'clamp'});
  return <div style={{opacity, transform:`translateY(${rise}px)`}}>{children}</div>;
};

export const EditorialMotion = ({timeline}: {timeline: Timeline}) => {
  const frame = useCurrentFrame();
  const scale = Math.min(timeline.width/1080,timeline.height/1920);
  const margin = {left:safe.left*scale,right:(1080-safe.right)*scale};
  const active = timeline.scenes.find(scene => scene.from <= frame && frame < scene.to);
  const shot = active?.shots.find(item => item.from <= frame && frame < item.to);
  const credit = {ru:'Видео: ', uz:'Video: '}[timeline.lang];
  const caption = timeline.captionPages?.find(page => page.start*30 <= frame && frame < page.end*30);
  const organization = timeline.organization;
  const identification = organization?.asset || organization?.demo_mark;
  const captionSize = Math.max(font.caption[0], Math.min(font.caption[1],
    midpoint(font.caption) * (timeline.captionOverrides?.[String(caption?.words[0]?.scene)] ?? timeline.captionScale)));
  const closing = frame >= timeline.endAt;
  return <AbsoluteFill style={{background:color.documentary_dark,color:color.paper,
    fontFamily:'Inter, "Noto Sans", Arial, sans-serif'}}>
    <FontBarrier fonts={timeline.fonts}/>
    {timeline.audio && <Audio src={staticFile(timeline.audio)}/>}
    {timeline.scenes.map((scene,index) => <Sequence key={scene.from} from={scene.from} durationInFrames={scene.to-scene.from}>
      <Footage scene={scene} scale={scale} heading={index === 0 ? timeline.hook : scene.label}/>
      {scene.accent && (scene.visualMode === 'graphics'
        ? <Plate accent={scene.accent} scale={scale}/>
        : <Sequence from={scene.accent.inFrame-scene.from} durationInFrames={scene.accent.outFrame-scene.accent.inFrame}>
            <div style={{position:'absolute',...margin,top:780*scale,color:color.paper,fontWeight:700,
              fontSize:font.headline[0]*scale,textWrap:'balance',lineHeight:1.08}}>
              <span style={{background:scrim,boxDecorationBreak:'clone',WebkitBoxDecorationBreak:'clone',
                padding:'6px 14px'}}>{scene.accent.heading}</span>
            </div>
          </Sequence>)}
      {index===0 && !scene.accent && scene.shots[0]?.asset &&
        <Sequence durationInFrames={Math.min(78,scene.to-scene.from)}>
        {/* The hook is the headline of the first 2.6 s: the news itself, over the first picture. */}
        <div style={{position:'absolute',...margin,top:785*scale,fontWeight:700,
          fontSize:font.headline[1]*scale,lineHeight:1.06,textWrap:'balance'}}>
          <Reveal length={Math.min(78,scene.to-scene.from)}>
            <div style={{height:6*scale,width:72*scale,background:color.nav_active_underline,marginBottom:14*scale}}/>
            <span style={{background:scrim,padding:'6px 14px',boxDecorationBreak:'clone',
              WebkitBoxDecorationBreak:'clone'}}>{timeline.hook}</span>
          </Reveal>
        </div>
      </Sequence>}
    </Sequence>)}
    {closing && <Plate accent={{kind:'key_message',heading:timeline.cta,value:'',detail:'',
      rows:[],evidence:'',inFrame:0,outFrame:1,source:timeline.sourceUrl ?? undefined}} scale={scale}/>}
    {identification && <div style={{position:'absolute',...margin,top:safe.top*scale,display:'flex',
      alignItems:'center',gap:16*scale,maxWidth:760*scale,width:'fit-content',fontWeight:600,
      fontSize:midpoint(font.agency_name)*scale,background:scrim,padding:8*scale,lineHeight:1.08}}>
      {organization?.asset ? <Img src={staticFile(organization.asset)} style={{objectFit:'contain',
        width:midpoint(video.agency_emblem_px_range)*scale,height:midpoint(video.agency_emblem_px_range)*scale}}/> :
        <span style={{background:color.primary,padding:14*scale}}>D</span>}
      <span style={{borderLeft:'1px solid '+color.nav_active_underline,paddingLeft:16*scale}}>{organization?.name}</span>
    </div>}
    <div style={{position:'absolute',...margin,top:(identification?310:safe.top)*scale,width:'fit-content',
      color:color.paper,background:scrim,fontSize:font.ai_disclosure[0]*scale,padding:'5px 10px',lineHeight:1.15}}>
      <b style={{marginRight:10*scale}}>{video.ai_disclosure_icon[timeline.lang]}</b>{video.ai_disclosure[timeline.lang]}
    </div>
    {shot?.sourceLabel && !closing && !(active?.visualMode === 'graphics' && active.accent) && <div style={{position:'absolute',...margin,
      top:((identification?310:safe.top)+62)*scale,width:'fit-content',color:color.paper,background:scrim,
      fontSize:font.ai_disclosure[0]*scale,padding:'5px 10px',lineHeight:1.15,opacity:.92}}>
      {credit}{shot.sourceLabel}
    </div>}
    {caption && !closing && <div style={{position:'absolute',...margin,bottom:(1920-safe.bottom)*scale,
      color:color.paper,fontWeight:600,fontSize:captionSize*scale,lineHeight:1.12,textWrap:'balance',
      overflowWrap:'anywhere'}}>
      <span style={{background:scrim,boxDecorationBreak:'clone',WebkitBoxDecorationBreak:'clone',
        padding:7*scale}}>{caption.words.map(word=>word.text).join(' ')}</span>
    </div>}
  </AbsoluteFill>;
};
