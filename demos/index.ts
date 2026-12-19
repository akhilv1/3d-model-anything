import type { RoomModule } from '../packages/room-runtime/types';
/** Rooms and objects shown in the viewer. Rooms and objects share one registry; `kind` tells them apart. */
export const ROOMS: RoomModule[] = [
  {id:'office-v4', label:'Wes’s office', build:async () => (await import('./office-v4')).officeV4.build()},
  {id:'sample-object', label:'Sample object · mug', kind:'object', build:async () => (await import('./sample-object')).sampleObject.build()},
];
export const CAPTURES = ROOMS;
export const roomById = (id:string|null) => ROOMS.find(r=>r.id===id) ?? ROOMS[0];
/** `?capture=<id>` (any kind) or the original `?room=<id>`. */
export const captureParam = (params: URLSearchParams) => params.get('capture') ?? params.get('room');
export type {BuiltRoom, CaptureKind, RoomModule} from '../packages/room-runtime/types';
