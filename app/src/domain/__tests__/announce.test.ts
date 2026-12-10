import { stateChangeAnnouncement } from '../announce';

const at = (state: Parameters<typeof stateChangeAnnouncement>[1]['state'], id = '794980D') => ({ id, state });

test('says and taps a real change of state', () => {
  expect(stateChangeAnnouncement(at('clear'), at('blocked'), 'Cooper St')).toEqual({ text: 'Cooper St is now blocked.', haptic: 'warning' });
  expect(stateChangeAnnouncement(at('blocked'), at('stopped'), 'Cooper St')).toEqual({ text: 'Cooper St is now stopped.', haptic: 'warning' });
  expect(stateChangeAnnouncement(at('stopped'), at('clear'), 'Cooper St')).toEqual({ text: 'Cooper St is now clear.', haptic: 'success' });
});

test('unknown and approaching are said without a tap', () => {
  expect(stateChangeAnnouncement(at('clear'), at('unknown'), 'Cooper St')).toEqual({ text: 'Cooper St status is unknown.', haptic: null });
  expect(stateChangeAnnouncement(at('clear'), at('approaching'), 'Cooper St')?.haptic).toBeNull();
});

test('nothing on the first reading, an unchanged state, or a switch to another crossing', () => {
  expect(stateChangeAnnouncement(null, at('blocked'), 'Cooper St')).toBeNull();
  expect(stateChangeAnnouncement(at('blocked'), at('blocked'), 'Cooper St')).toBeNull();
  expect(stateChangeAnnouncement(at('clear', 'A'), at('blocked', 'B'), 'Cooper St')).toBeNull();
});
