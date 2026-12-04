import {interpolate, useCurrentFrame} from 'remotion';

const symbols = [
  [/keeping distance|standing back/i, 'M13 54h74 M23 44 13 54l10 10 M77 44l10 10-10 10 M50 28v7 M50 73v7'],
  [/animal shelter|kennel/i, 'M16 47 50 20l34 27 M22 44v36h56V44 M39 80V64a11 11 0 0 1 22 0v16'],
  [/dog|cat|volunteer|sidewalk/i, 'M30 61c-1-8 6-14 12-17 5-3 11-3 16 0 6 3 13 9 12 17-1 8-11 9-20 5-9 4-19 3-20-5Z M27 47c-6 1-11-5-12-10s1-8 5-8c6 0 11 7 11 12 0 3-1 5-4 6Z M41 38c-5 0-10-6-10-12s2-9 6-9c6 0 10 6 10 12s-2 9-6 9Z M59 38c-4 0-6-3-6-9s4-12 10-12c4 0 6 3 6 9s-5 12-10 12Z M73 47c-3-1-4-3-4-6 0-5 5-12 11-12 4 0 6 3 5 8s-6 11-12 10Z'],
  [/card|keypad/i, 'M15 27h70v48H15z M15 42h70 M25 61h19 M56 61h14'],
  [/ends a phone|lowering phone/i, 'M29 16h42v70H29z M44 25h12 M46 77h8 M41 43l18 18 M59 43L41 61'],
  [/phone|call|conversation/i, 'M29 16h42v70H29z M44 25h12 M46 77h8 M39 49h1 M49 49h1 M59 49h1'],
  [/laundry|washing machine/i, 'M19 17h62v66H19z M19 33h62 M29 25h6 M59 25h11 M69 57a19 19 0 1 1-38 0 19 19 0 0 1 38 0Z M33 58c10 9 17-4 25 1 4 2 7 2 11 1'],
  [/dishwasher|plate|basin|bowl/i, 'M15 46h70c-4 18-17 29-35 29S19 64 15 46Z M28 81h44 M32 37c13-9 23 6 36-3 M41 26c8-5 14-5 22-2'],
  [/fridge|refrigerator/i, 'M28 16h44v67H28z M28 41h44 M36 29h6 M36 50h6 M29 89v-6 M71 89v-6'],
  [/shower/i, 'M18 50V33c0-8 7-15 15-15h5c8 0 15 7 15 15v4 M42 48c0-6 5-11 11-11h15c6 0 11 5 11 11z M46 59l-4 8 M59 59l-4 8 M72 59l-4 8 M55 74l-4 8 M68 74l-4 8'],
  [/water|tap|faucet|plumbing|sink/i, 'M17 56V45h22V34h-9v-7h29v7h-9v11h14c11 0 18 7 18 18H68c0-4-2-6-6-6H17Z M74 73c-3 4-6 7-6 10a6 6 0 0 0 12 0c0-3-3-6-6-10Z'],
] as const;

export const SceneIllustration = ({intent, accent}: {intent?: string; accent: string}) => {
  const frame = useCurrentFrame();
  const symbol = intent && symbols.find(([pattern]) => pattern.test(intent));
  if (!symbol) return null;
  const fade = interpolate(frame, [0, 8], [.5, 1], {extrapolateRight: 'clamp'});
  return <svg viewBox="0 0 100 100" aria-hidden="true" style={{position: 'absolute',
    right: '16%', top: '21%', width: '35%', height: '21%', opacity: fade}}>
    <rect x="1" y="1" width="98" height="98" rx="21" fill={accent} fillOpacity=".08"
      stroke={accent} strokeOpacity=".24"/>
    <path d={symbol[1]} fill="none" stroke={accent} strokeWidth="2.7" strokeLinecap="round"
      strokeLinejoin="round"/>
  </svg>;
};
