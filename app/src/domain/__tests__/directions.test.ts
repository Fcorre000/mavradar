import { chosenMapsApp, directionsUrl, mapsAppsFor } from '../directions';

test('iPhone offers Apple Maps first; Android has no Apple Maps', () => {
  expect(mapsAppsFor('ios')).toEqual(['apple', 'google', 'waze']);
  expect(mapsAppsFor('android')).toEqual(['google', 'waze']);
});

test('nothing picked, or an app the phone lacks, falls back to the phone default', () => {
  expect(chosenMapsApp(null, 'ios')).toBe('apple');
  expect(chosenMapsApp(null, 'android')).toBe('google');
  expect(chosenMapsApp('apple', 'android')).toBe('google');
  expect(chosenMapsApp('waze', 'android')).toBe('waze');
});

test('each app gets driving directions to the point', () => {
  expect(directionsUrl('apple', 32.7, -97.1)).toBe('https://maps.apple.com/?daddr=32.7,-97.1&dirflg=d');
  expect(directionsUrl('google', 32.7, -97.1)).toBe('https://www.google.com/maps/dir/?api=1&destination=32.7,-97.1&travelmode=driving');
  expect(directionsUrl('waze', 32.7, -97.1)).toBe('https://waze.com/ul?ll=32.7,-97.1&navigate=yes');
});
