import {AbsoluteFill, interpolate, useCurrentFrame, useVideoConfig} from 'remotion';

const Heading = () => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  return (
    <div
      style={{
        opacity: interpolate(frame, [0, fps / 2], [0, 1], {extrapolateRight: 'clamp'}),
      }}
    >
      <p lang="uz" style={{fontSize: 86, margin: '0 0 32px', fontWeight: 700}}>
        Oʻzbekcha ovoz
      </p>
      <p lang="ru" style={{fontSize: 68, margin: 0, fontWeight: 700}}>
        Русская озвучка
      </p>
    </div>
  );
};

export const SmokeVertical = () => (
  <AbsoluteFill
    style={{
      background: 'linear-gradient(160deg, #0B203A, #163B56)',
      color: '#F4F8FA',
      fontFamily: '"Noto Sans", sans-serif',
      padding: '180px 112px',
      justifyContent: 'center',
    }}
  >
    <div style={{color: '#65E1CC', fontSize: 47, marginBottom: 86}}>
      Demo Agency
    </div>
    <Heading />
    <div style={{position: 'absolute', left: 112, bottom: 180, fontSize: 31}}>
      Проверка рендера · Создано с помощью ИИ
    </div>
  </AbsoluteFill>
);
