import * as THREE from 'three';
import { lathe, tube } from '../../packages/room-runtime/helpers';
import { buildObjectStage } from '../../packages/room-runtime/object-stage';
import type { PhotoPose, RoomModule, V3 } from '../../packages/room-runtime/types';

/**
 * A small procedural object (a mug, 9.6 cm tall) that exercises object mode end to end:
 * object frame (support at y = 0), studio lighting, close-up cameras and matched-camera
 * renders from posed "photos". It is synthetic: there are no reference photos or scan.
 * Replace it with your own captures; see .agents/skills/scan-to-threejs/references/object-capture.md.
 */
const HEIGHT = 0.096, RADIUS = 0.041, WALL = 0.0035;

/** Four views on a 32 cm ring, 18 cm above the table, looking at the mug's middle (like a phone orbit). */
function orbitPhotos(): PhotoPose[] {
  const target = new THREE.Vector3(0, HEIGHT / 2, 0);
  return [20, 110, 200, 290].map((deg) => {
    const a = THREE.MathUtils.degToRad(deg);
    const position = new THREE.Vector3(Math.cos(a) * 0.32, 0.18, Math.sin(a) * 0.32);
    const forward = target.clone().sub(position).normalize();
    const right = forward.clone().cross(new THREE.Vector3(0, 1, 0)).normalize();
    const up = right.clone().cross(forward).normalize();
    return { url: '', position: position.toArray(), forward: forward.toArray(), up: up.toArray(), fovY: 63.4, aspect: 0.75 };
  });
}

export const sampleObject: RoomModule = {
  id: 'sample-object',
  label: 'Sample object · mug',
  kind: 'object',
  async build() {
    const glaze = new THREE.MeshPhysicalMaterial({ color: '#2f5d7c', roughness: 0.28, clearcoat: 0.6, clearcoatRoughness: 0.2 });
    const clay = new THREE.MeshStandardMaterial({ color: '#d9cbb4', roughness: 0.9 });
    const mug = new THREE.Group();
    mug.name = 'mug';
    // Profile from the foot up the outside, over the rim, down the inside to the floor.
    const profile: [number, number][] = [
      [0, 0], [RADIUS - 0.006, 0], [RADIUS - 0.004, 0.002], [RADIUS, 0.008], [RADIUS, HEIGHT - 0.002],
      [RADIUS - WALL / 2, HEIGHT], [RADIUS - WALL, HEIGHT - 0.002], [RADIUS - WALL, 0.012], [RADIUS - WALL - 0.004, 0.008], [0, 0.008],
    ];
    glaze.side = THREE.DoubleSide;
    mug.add(lathe(profile, glaze, 64));
    const foot = lathe([[0, 0.0004], [RADIUS - 0.0062, 0.0004], [RADIUS - 0.0062, 0.0006], [0, 0.0006]], clay, 48);
    mug.add(foot);
    const handle: V3[] = [];
    for (let i = 0; i <= 16; i++) {
      const t = i / 16, a = -Math.PI / 2 + t * Math.PI;
      handle.push([RADIUS - 0.002 + Math.cos(a) * 0.026, HEIGHT * 0.52 - Math.sin(a) * 0.03, 0]);
    }
    mug.add(tube(handle, 0.0055, glaze, 48));
    return buildObjectStage({ model: mug, photos: orbitPhotos() });
  },
};
