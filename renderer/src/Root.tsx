import {Composition} from 'remotion';
import {Short9x16, type Timeline} from './Short9x16';
import {SmokeVertical} from './SmokeVertical';

const sample: Timeline = {
  width: 1080, height: 1920, frames: 90, lang: 'uz', hook: 'Hayvonlarga yordam', title: 'Yordam',
  agency: 'Demo Agency', cta: 'Boshpanadan soʻrang', source: '', badge: 'Sunʼiy intellekt yordamida tayyorlangan',
  audio: '', endAt: 75, words: [], captionScale: 1, showSteps: false,
  colors: {navy: '#0B203A', paper: '#F4F8FA', accent: '#65E1CC'}, font: 'Noto Sans',
  scenes: [{from: 0, to: 75, label: 'Yordam bering', shots: [
    {from: 0, to: 75, asset: null, kind: 'kinetic', motion: 1},
  ]}],
};

export const Root = () => (
  <>
    <Composition id="SmokeVertical" component={SmokeVertical}
      width={1080} height={1920} fps={30} durationInFrames={90}/>
    <Composition id="Short9x16" component={Short9x16}
      width={1080} height={1920} fps={30} durationInFrames={90}
      defaultProps={sample}
      calculateMetadata={({props}) => ({
        width: props.width, height: props.height, durationInFrames: props.frames,
      })}/>
  </>
);
