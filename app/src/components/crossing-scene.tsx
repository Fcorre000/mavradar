import { useEffect, useState } from 'react';
import { Animated, Easing, StyleSheet, View } from 'react-native';
import Svg, { Circle, G, Line, Polygon, Rect } from 'react-native-svg';

import { NATIVE_DRIVER, useAlternating, useMotionAllowed } from '@/components/scene-motion';
import { T } from '@/components/text';
import type { Scenery } from '@/constants/styles';
import type { CrossingState } from '@/constants/theme';
import { scenePlan, type ScenePlan } from '@/domain/scene';
import { useScheme, useStyle, useTheme } from '@/hooks/use-theme';

/** Unknown: the same scene in neutral grays, so it reads as "no data" and never as a calm crossing. */
const GRAY: Record<'light' | 'dark', Scenery> = {
  light: { ground: '#E3E4E6', road: '#A9ACB0', dash: '#E3E4E6', ballast: '#B0B3B7', tie: '#979A9E', rail: '#7E8288', post: '#6B6F75', planks: '#B0B3B7' },
  dark: { ground: '#26292D', road: '#3A3D42', dash: '#4A4D52', ballast: '#4A4D52', tie: '#43464A', rail: '#6B6F75', post: '#55595F', planks: '#4A4D52' },
};

/** Rolling stock: freight oxide, brown and gray, never a status color (the same cars as the crossing model). */
const CARS = [
  { side: '#93391F', top: '#B65335', door: '#6A2918' },
  { side: '#6B4A38', top: '#8A6650', door: '#4E372A' },
  { side: '#7C8187', top: '#9DA2A8', door: '#575C62' },
] as const;
const LOCO = { body: '#3D4757', top: '#5C6880', cab: '#2F3846', window: '#141B24', stripe: '#E8DFC8', lamp: '#FFE9A8' };
const WHEEL = '#1E1F22';
const ARM_STRIPE = '#C62828';
const LAMP_LIT = '#FF4D3D';
const LAMP_DARK = '#4A1A16';
const LAMP_GRAY = { light: '#9FA3A9', dark: '#4A4D52' } as const;

/** How sharp the same train is drawn. */
const EDGES = {
  soft: { car: 3, roof: 2, cab: 4, window: 1.5, light: 2.5, wheel: 3.5, cross: 1, pivot: 3, cap: 'round', outline: 'none', rail: 3 },
  crisp: { car: 1.5, roof: 1, cab: 1.5, window: 1, light: 2.5, wheel: 3.5, cross: 0.5, pivot: 3, cap: 'butt', outline: 'rgba(0,0,0,0.3)', rail: 2 },
  square: { car: 0, roof: 0, cab: 0, window: 0, light: 0, wheel: 0, cross: 0, pivot: 0, cap: 'butt', outline: 'rgba(0,0,0,0.35)', rail: 2 },
} as const;
type Edges = (typeof EDGES)[keyof typeof EDGES];

/** The scene in view units; it fills the card's width. */
const W = 358;
const H = 150;
/** Cars are 64 units apart; one loop moves the train three cars, so the color sequence repeats seamlessly. */
const PITCH = 64;
const LOOP = PITCH * 3;
/** Slow enough to read as a train rolling through, not a busy animation (the model's pace). */
const LOOP_MS = 9600;
/** The train layer reaches this far left of the view, so cars can roll in. */
const OFF = PITCH * 3;
const TRAIN_W = OFF + W + PITCH * 2;
/** An approaching train rolls in from off the left edge and stops short of the road. */
const APPROACH_FROM = -120;
const APPROACH_TO = 60;
const APPROACH_MS = 3500;
const APPROACH_HOLD_MS = 1500;

/** Civic's motion: a car length at a time. */
const steps = (n: number) => (t: number) => Math.floor(t * n) / n;

const LABEL: Record<CrossingState, string> = {
  clear: 'no train, gates up.',
  approaching: 'a train is coming toward the crossing, the lights are flashing and the gates are down.',
  blocked: 'a moving train is on the crossing, the lights are flashing and the gates are down.',
  stopped: 'a stopped train is on the crossing and the gates are down.',
  unknown: 'gray, no current sensor data.',
};

/** Clarity's caption row: what is on the track, and how it moves. */
const CAPTION: Record<CrossingState, [string, string]> = {
  clear: ['Track is empty', 'Gates up'],
  approaching: ['Train coming', 'Gates down'],
  blocked: ['Train on the crossing', 'Moving'],
  stopped: ['Train stopped on the crossing', 'Not moving'],
  unknown: ['No sensor data', ''],
};

/** Civic's footer line, under the board. */
const BOARD: Record<CrossingState, string> = {
  clear: 'All clear',
  approaching: 'Train approaching',
  blocked: 'Crossing occupied · moving',
  stopped: 'Crossing occupied · not moving',
  unknown: 'No sensor data',
};

/**
 * The crossing from the side, for Signal, Clarity and Civic (Model Crossing has its tabletop model
 * instead). Road, ballasted track, a crossbuck mast on each side with two lamps and a gate arm, and
 * freight cars with a locomotive. A train near the crossing lowers the gates and flashes the lamps;
 * a blocked crossing shows the cars rolling through, a stopped one shows them standing, and an
 * approaching one shows the locomotive rolling in and stopping short of the road. Unknown is gray,
 * with no train, gate arms or lit lamps. The status card under it still says the state in words.
 *
 * Each style draws the same train as sharp as itself (`trainScene` in styles.ts): Signal soft,
 * Clarity crisp with a caption row, Civic square, stepping a car length at a time, with a rule in
 * the theme's primary color under the occupied track.
 *
 * Performance: stacked layers, like the model. The scenery and the masts are drawn once per state;
 * the train moves by a native transform and the lamps by native opacity, so motion never re-renders.
 * Motion runs only while Status is on screen, the app is in front and reduced motion is off.
 */
export function CrossingScene({ state, name }: { state: CrossingState; name: string }) {
  const appStyle = useStyle();
  const theme = useTheme();
  const scheme = useScheme();
  const motion = useMotionAllowed();
  const [width, setWidth] = useState(0);
  const look = appStyle.trainScene;
  if (!look) return null;
  const plan = scenePlan(state, motion);
  const e = EDGES[look.edges];
  const s = plan.gray ? GRAY[scheme] : look.scenery[scheme];
  const scale = width / W;
  const layer = { width, height: H * scale, viewBox: `0 0 ${W} ${H}` };
  const rule = look.extra === 'board' && plan.train !== 'none' ? (plan.train === 'approaching' ? [0, 134] : [134, 90]) : null;
  const [left, right] = CAPTION[state];

  return (
    <View style={{ borderRadius: appStyle.radius.card, backgroundColor: theme.backgroundElement, overflow: 'hidden' }}>
      {look.extra === 'board' ? (
        <View style={styles.boardHead}>
          <T v="kicker" weight={600} color={theme.textSecondary} style={styles.shrink}>
            {`${name} · main track`}
          </T>
          <T v="kicker" color={theme.textSecondary}>
            {plan.gates === 'up' ? 'Gates up' : plan.gates === 'down' ? 'Gates down' : ''}
          </T>
        </View>
      ) : null}
      <View
        onLayout={(ev) => setWidth(ev.nativeEvent.layout.width)}
        style={{ height: layer.height }}
        accessible
        accessibilityRole="image"
        accessibilityLabel={`${name} crossing: ${LABEL[state]}`}>
        {width > 0 ? (
          <>
            <Ground s={s} e={e} layer={layer} />
            {plan.train !== 'none' ? <Train plan={plan} e={e} step={look.motion === 'step'} scale={scale} /> : null}
            <Masts s={s} e={e} plan={plan} square={look.edges === 'square'} rule={rule} ruleColor={theme.primary} lampOff={plan.lamps === 'gray' ? LAMP_GRAY[scheme] : LAMP_DARK} layer={layer} />
            {plan.lamps === 'lit' || plan.lamps === 'flashing' ? <Lamps flashing={plan.lamps === 'flashing'} square={look.edges === 'square'} layer={layer} /> : null}
          </>
        ) : null}
      </View>
      {look.extra === 'caption' ? (
        <View style={[styles.caption, { borderTopColor: theme.divider }]}>
          <T weight={600} style={styles.shrink}>
            {left}
          </T>
          <T color={theme.textSecondary}>{right}</T>
        </View>
      ) : null}
      {look.extra === 'board' ? (
        <T v="kicker" style={styles.boardFoot}>
          {BOARD[state]}
        </T>
      ) : null}
    </View>
  );
}

type Layer = { width: number; height: number; viewBox: string };

/** Ground, road and track: redrawn only when the state, the theme or the size changes. */
function Ground({ s, e, layer }: { s: Scenery; e: Edges; layer: Layer }) {
  return (
    <Svg {...layer} style={StyleSheet.absoluteFill}>
      <Rect x={0} y={108} width={W} height={42} fill={s.ground} />
      <Polygon points="168,62 190,62 224,150 134,150" fill={s.road} />
      <Line x1={179} y1={114} x2={179} y2={150} stroke={s.dash} strokeWidth={2} strokeDasharray="6 6" />
      <Rect x={0} y={100} width={W} height={9} fill={s.ballast} />
      <Line x1={0} y1={105} x2={W} y2={105} stroke={s.tie} strokeWidth={5} strokeDasharray="3 7" />
      <Rect x={150} y={99} width={58} height={9} fill={s.planks} />
      <Line x1={0} y1={100} x2={W} y2={100} stroke={s.rail} strokeWidth={e.rail} />
    </Svg>
  );
}

/** The train, moved as one native transform: rolling cars, or a locomotive rolling in. */
function Train({ plan, e, step, scale }: { plan: ScenePlan; e: Edges; step: boolean; scale: number }) {
  const [x] = useState(() => new Animated.Value(0));
  useEffect(() => {
    if (plan.train === 'consist') {
      x.setValue(0);
      if (!plan.moving) return;
      const easing = step ? steps(12) : Easing.linear;
      const loop = Animated.loop(Animated.timing(x, { toValue: LOOP, duration: LOOP_MS, easing, useNativeDriver: NATIVE_DRIVER }));
      loop.start();
      return () => loop.stop();
    }
    x.setValue(plan.moving ? APPROACH_FROM : APPROACH_TO);
    if (!plan.moving) return;
    const easing = step ? steps(6) : Easing.out(Easing.cubic);
    const roll = Animated.timing(x, { toValue: APPROACH_TO, duration: APPROACH_MS, easing, useNativeDriver: NATIVE_DRIVER });
    const loop = Animated.loop(Animated.sequence([roll, Animated.delay(APPROACH_HOLD_MS)]));
    loop.start();
    return () => loop.stop();
  }, [plan.train, plan.moving, step, x]);

  const cars =
    plan.train === 'consist'
      ? Array.from({ length: 10 }, (_, i) => <Car key={i} x={-OFF + i * PITCH} k={i % 3} e={e} />)
      : [<Car key="a" x={-192} k={0} e={e} />, <Car key="b" x={-128} k={1} e={e} />, <Car key="c" x={-64} k={2} e={e} />, <Loco key="l" x={0} e={e} />];
  return (
    <Animated.View
      pointerEvents="none"
      style={{ position: 'absolute', top: 0, left: -OFF * scale, width: TRAIN_W * scale, height: H * scale, transform: [{ translateX: Animated.multiply(x, scale) }] }}>
      <Svg width={TRAIN_W * scale} height={H * scale} viewBox={`${-OFF} 0 ${TRAIN_W} ${H}`}>
        {cars}
      </Svg>
    </Animated.View>
  );
}

function Wheels({ x, at, e }: { x: number; at: readonly number[]; e: Edges }) {
  return (
    <>
      {at.map((o) => (
        <Rect key={o} x={x + o} y={94.5} width={7} height={7} rx={e.wheel} fill={WHEEL} />
      ))}
    </>
  );
}

function Car({ x, k, e }: { x: number; k: number; e: Edges }) {
  const c = CARS[k];
  return (
    <G>
      <Rect x={x} y={74} width={60} height={22} rx={e.car} fill={c.side} stroke={e.outline} strokeWidth={1} />
      <Rect x={x} y={74} width={60} height={5} rx={e.roof} fill={c.top} />
      <Rect x={x + 24} y={78} width={12} height={16} fill={c.door} />
      {[8, 16, 44, 52].map((r) => (
        <Line key={r} x1={x + r} y1={81} x2={x + r} y2={93} stroke={c.door} strokeWidth={1} />
      ))}
      <Wheels x={x} at={[6.5, 14.5, 38.5, 46.5]} e={e} />
    </G>
  );
}

function Loco({ x, e }: { x: number; e: Edges }) {
  return (
    <G>
      <Rect x={x} y={70} width={64} height={26} rx={e.cab} fill={LOCO.body} stroke={e.outline} strokeWidth={1} />
      <Rect x={x} y={70} width={64} height={5} rx={e.roof} fill={LOCO.top} />
      <Rect x={x + 44} y={70} width={20} height={15} rx={e.cab} fill={LOCO.cab} />
      <Rect x={x + 48} y={73} width={12} height={7} rx={e.window} fill={LOCO.window} />
      <Rect x={x} y={87} width={64} height={3} fill={LOCO.stripe} />
      <Rect x={x + 59.5} y={77.5} width={5} height={5} rx={e.light} fill={LOCO.lamp} />
      <Wheels x={x} at={[8.5, 16.5, 40.5, 48.5]} e={e} />
    </G>
  );
}

/** The two masts stand in front of the train: one each side of the road. Lamp positions are shared with Lamps. */
const MASTS = [
  { x: 120, pivot: 124, armTo: 178, up: -82 },
  { x: 238, pivot: 234, armTo: 180, up: 82 },
] as const;

/** The masts, gates and unlit lamps, and Civic's rule under the occupied track: in front of the train. */
function Masts({
  s,
  e,
  plan,
  square,
  rule,
  ruleColor,
  lampOff,
  layer,
}: {
  s: Scenery;
  e: Edges;
  plan: ScenePlan;
  square: boolean;
  rule: number[] | null;
  ruleColor: string;
  lampOff: string;
  layer: Layer;
}) {
  const lit = plan.lamps === 'lit' || plan.lamps === 'flashing';
  return (
    <Svg {...layer} style={StyleSheet.absoluteFill} pointerEvents="none">
      {rule ? <Rect x={rule[0]} y={111} width={rule[1]} height={2} fill={ruleColor} /> : null}
      {MASTS.map((m) => (
        <G key={m.x}>
          <Rect x={m.x - 1.5} y={34} width={3} height={78} fill={s.post} />
          {[35, -35].map((a) => (
            <Rect key={a} x={m.x - 16} y={31.5} width={32} height={5} rx={e.cross} fill="#FFFFFF" stroke={s.post} strokeWidth={1} transform={`rotate(${a} ${m.x} 34)`} />
          ))}
          <Rect x={m.x - 14} y={52} width={28} height={4} fill={s.post} />
          {[-10, 10].map((d) =>
            square ? (
              <G key={d}>
                <Rect x={m.x + d - 7} y={53} width={14} height={14} fill={s.post} />
                {lit ? null : <Rect x={m.x + d - 4.5} y={55.5} width={9} height={9} fill={lampOff} />}
              </G>
            ) : (
              <G key={d}>
                <Circle cx={m.x + d} cy={60} r={7} fill={s.post} />
                {lit ? null : <Circle cx={m.x + d} cy={60} r={4.5} fill={lampOff} />}
              </G>
            ),
          )}
          {plan.gates === 'none' ? null : (
            <G transform={plan.gates === 'up' ? `rotate(${m.up} ${m.pivot} 86)` : undefined}>
              {/* A dark edge keeps the white arm visible on a light panel. */}
              <Line x1={m.pivot} y1={86} x2={m.armTo} y2={86} stroke={s.post} strokeWidth={6} strokeLinecap={e.cap} />
              <Line x1={m.pivot} y1={86} x2={m.armTo} y2={86} stroke="#FFFFFF" strokeWidth={4} strokeLinecap={e.cap} />
              <Line x1={m.pivot + Math.sign(m.armTo - m.pivot) * 4} y1={86} x2={m.armTo} y2={86} stroke={ARM_STRIPE} strokeWidth={4} strokeDasharray="7 7" />
            </G>
          )}
          <Rect x={m.pivot - 3} y={83} width={6} height={6} rx={e.pivot} fill={s.post} />
        </G>
      ))}
    </Svg>
  );
}

/** Lit lamps as two layers taking turns on native opacity: each mast's lamps alternate, the two masts out of step. */
const LAMP_SETS = [
  [MASTS[0].x - 10, MASTS[1].x + 10],
  [MASTS[0].x + 10, MASTS[1].x - 10],
] as const;

function Lamps({ flashing, square, layer }: { flashing: boolean; square: boolean; layer: Layer }) {
  const opacities = useAlternating(flashing);
  return (
    <>
      {LAMP_SETS.map((set, i) => (
        <Animated.View key={i} style={[StyleSheet.absoluteFill, { opacity: opacities[i] }]} pointerEvents="none">
          <Svg {...layer}>
            {set.map((x) =>
              square ? (
                <Rect key={x} x={x - 4.5} y={55.5} width={9} height={9} fill={LAMP_LIT} />
              ) : (
                <G key={x}>
                  <Circle cx={x} cy={60} r={6.5} fill={LAMP_LIT} opacity={0.35} />
                  <Circle cx={x} cy={60} r={4.5} fill={LAMP_LIT} />
                </G>
              ),
            )}
          </Svg>
        </Animated.View>
      ))}
    </>
  );
}

const styles = StyleSheet.create({
  shrink: { flexShrink: 1 },
  caption: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'baseline', gap: 12, marginHorizontal: 16, paddingTop: 12, paddingBottom: 14, borderTopWidth: StyleSheet.hairlineWidth },
  boardHead: { flexDirection: 'row', justifyContent: 'space-between', gap: 12, paddingHorizontal: 14, paddingTop: 10 },
  boardFoot: { paddingHorizontal: 14, paddingBottom: 10 },
});
