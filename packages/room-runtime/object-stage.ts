import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { PLYLoader } from 'three/addons/loaders/PLYLoader.js';
import type { BuiltRoom, PhotoPose, V3 } from './types';

export interface ObjectStageOptions {
  /** The modeled object in object coordinates: meters, +Y up, support surface at y = 0,
   * footprint centered on the origin (the frame bundle_to_object.py writes). */
  model: THREE.Object3D;
  /** LiDAR size [x, y, z] from object.json `bounds.size`; defaults to the model's own box. */
  size?: V3;
  /** 'table' (default) adds a neutral surface for contact shadows; 'none' leaves the object floating. */
  stage?: 'table' | 'none';
  /** Scan/Overlay reference: object-points.ply, or a reconstructed .ply/.glb in object coordinates. */
  referenceUrl?: string;
  /** Posed photos in object coordinates, for matched-camera comparisons. */
  photos?: PhotoPose[];
  exposure?: number;
}

/**
 * Wrap a modeled object in everything the viewer and capture page expect from a BuiltRoom:
 * studio lighting scaled to the object, a contact-shadow surface, close-up cameras and an
 * optional scan reference. Objects have no walls or ceiling and cannot be walked.
 */
export function buildObjectStage(o: ObjectStageOptions): BuiltRoom {
  const group = new THREE.Group();
  group.name = 'object-stage';
  group.add(o.model);
  o.model.traverse((m) => {
    if ((m as THREE.Mesh).isMesh) { m.castShadow = true; m.receiveShadow = true; }
  });
  const box = new THREE.Box3().setFromObject(o.model);
  const size = o.size ?? (box.isEmpty() ? [0.2, 0.2, 0.2] : box.getSize(new THREE.Vector3()).toArray() as V3);
  const span = Math.max(size[0], size[1], size[2], 0.02);

  if ((o.stage ?? 'table') === 'table') {
    const table = new THREE.Mesh(
      new THREE.CircleGeometry(Math.max(span * 2.5, 0.15), 64),
      new THREE.MeshStandardMaterial({ color: '#8d877d', roughness: 0.85, metalness: 0 }),
    );
    table.name = 'support-surface';
    table.rotation.x = -Math.PI / 2;
    table.position.y = -0.0005;
    table.receiveShadow = true;
    group.add(table);
  }

  const lights = new THREE.Group();
  lights.name = 'object-lights';
  lights.add(new THREE.HemisphereLight('#f4f1ea', '#5d5850', 0.6));
  const key = new THREE.DirectionalLight('#fff6ea', 2.4);
  key.position.set(span * 2.2, span * 3.2, span * 1.6);
  key.castShadow = true;
  key.shadow.mapSize.set(2048, 2048);
  const reach = span * 2.2;
  Object.assign(key.shadow.camera, { left: -reach, right: reach, top: reach, bottom: -reach, near: span * 0.2, far: span * 8 });
  key.shadow.bias = -0.0004;
  key.shadow.normalBias = span * 0.004;
  const fill = new THREE.DirectionalLight('#e3ecff', 0.7);
  fill.position.set(-span * 2.5, span * 1.5, span * 1.2);
  const rim = new THREE.DirectionalLight('#ffffff', 0.9);
  rim.position.set(-span * 0.5, span * 2, -span * 3);
  for (const light of [key, fill, rim]) {
    light.target.position.set(0, size[1] / 2, 0);
    lights.add(light, light.target);
  }

  const target: V3 = [0, size[1] / 2, 0];
  const distance = span * 2.4 + 0.05;
  const dir = new THREE.Vector3(1, 0.75, 1.3).normalize().multiplyScalar(distance);
  const orbit: V3 = [dir.x, target[1] + dir.y, dir.z];

  return {
    kind: 'object',
    group,
    lights,
    walls: [],
    ceiling: [],
    wallTop: size[1],
    exposure: o.exposure ?? 1.0,
    render: { ao: { radius: Math.min(0.35, span * 0.12), intensity: 0.6, thickness: span * 0.5 } },
    walkable: () => false,
    camera: { orbit, target, walk: orbit, walkLook: target },
    environment: { center: [0, size[1] + span, 0], intensity: 0.75, studio: true },
    referenceAvailable: Boolean(o.referenceUrl),
    referenceKind: 'scan',
    photos: o.photos,
    async loadReference(onProgress) {
      if (!o.referenceUrl) return new THREE.Group();
      const url = o.referenceUrl;
      const progress = (e: ProgressEvent) => { if (e.total) onProgress?.(e.loaded / e.total); };
      if (url.endsWith('.glb') || url.endsWith('.gltf')) {
        const gltf = await new GLTFLoader().loadAsync(url, progress);
        return gltf.scene;
      }
      const geometry = await new PLYLoader().loadAsync(url, progress);
      if (geometry.index) {
        if (!geometry.hasAttribute('normal')) geometry.computeVertexNormals();
        const material = new THREE.MeshBasicMaterial({ vertexColors: geometry.hasAttribute('color'), color: geometry.hasAttribute('color') ? '#fff' : '#ffb04a', side: THREE.DoubleSide });
        return new THREE.Mesh(geometry, material);
      }
      const points = new THREE.Points(geometry, new THREE.PointsMaterial({
        size: Math.max(span / 160, 0.0015), color: geometry.hasAttribute('color') ? '#fff' : '#ffb04a', vertexColors: geometry.hasAttribute('color'),
      }));
      points.name = 'object-scan-points';
      return points;
    },
  };
}
