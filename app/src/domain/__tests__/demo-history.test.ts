import { DemoEngine } from '@/data/demo-engine';
import { LAUNCH_CROSSING } from '@/domain/crossings';
import { blockageStats } from '@/domain/stats';
import { startOfDay } from '@/domain/time';

const DAY = 86_400_000;

describe('DemoEngine history', () => {
  test('a crossing with no recorded blockages', async () => {
    const engine = new DemoEngine();

    const stats = await engine.getHistory('794984F', 7);

    expect(stats).toEqual({ count: 0, typicalMin: null, typicalStoppedMin: null, longest: null, hours: Array(24).fill(0), perDay: Array(7).fill(0) });
    expect(await engine.getBlockages('794984F', 7)).toEqual([]);
    expect(await engine.getLastBlockage('794984F')).toBeNull();
  });

  // Jira SCRUM-68: the demo looks exactly as before, when History computed these itself.
  test.each([7, 30] as const)('the same numbers and list as before, %i days', async (rangeDays) => {
    const engine = new DemoEngine();
    const snapshot = engine.snapshot();
    const before = blockageStats(snapshot.events, LAUNCH_CROSSING.id, startOfDay(snapshot.now) + DAY - 1, rangeDays);

    const stats = await engine.getHistory(LAUNCH_CROSSING.id, rangeDays);
    const blockages = await engine.getBlockages(LAUNCH_CROSSING.id, rangeDays);

    expect(before.count).toBeGreaterThan(0);
    expect(stats.count).toBe(before.count);
    expect(stats.typicalMin).toBe(before.typicalMin);
    expect(stats.typicalStoppedMin).toBe(before.typicalStoppedMin);
    expect(stats.perDay).toEqual(before.perDay);
    expect(stats.longest).toEqual({ durationMin: before.longest?.durationMin, stopped: before.longest?.stopped });
    expect(stats.hours).toEqual(before.hours);
    expect(blockages).toEqual(before.events);
  });

  // Status and the crossing sheet showed the newest of the snapshot's events.
  test('the last blockage is the newest one', async () => {
    const engine = new DemoEngine();
    const mine = engine.snapshot().events.filter((ev) => ev.crossingId === LAUNCH_CROSSING.id);

    expect(await engine.getLastBlockage(LAUNCH_CROSSING.id)).toEqual(mine[mine.length - 1]);
  });
});
