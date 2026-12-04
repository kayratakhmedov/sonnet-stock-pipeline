import {Composition} from 'remotion';
import {SmokeVertical} from './SmokeVertical';

export const Root = () => (
  <Composition
    id="SmokeVertical"
    component={SmokeVertical}
    width={1080}
    height={1920}
    fps={30}
    durationInFrames={90}
  />
);
