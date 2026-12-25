/** Draws a part's 3D model on its footprint. */
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import type { Point3 } from '../../types/backend';

// ------------------------------------------------------------- KiCad's text

type Node = string | Node[];

function parse(text: string): Node[] {
  const top: Node[] = [];
  const open: Node[][] = [top];
  for (const [token] of text.matchAll(/"(?:[^"\\]|\\.)*"|[()]|[^\s()"]+/g)) {
    if (token === '(') {
      const list: Node[] = [];
      open[open.length - 1].push(list);
      open.push(list);
    } else if (token === ')') open.pop();
    else open[open.length - 1]?.push(token.startsWith('"') ? token.slice(1, -1).replace(/\\(.)/g, '$1') : token);
  }
  return top;
}

const all = (tree: Node[], name: string) => tree.filter((node): node is Node[] => Array.isArray(node) && node[0] === name);
const first = (tree: Node[], name: string) => all(tree, name)[0];
const number = (node: Node | undefined) => (typeof node === 'string' ? Number.parseFloat(node) || 0 : 0);
const point = (node: Node[] | undefined): [number, number] => [number(node?.[1]), number(node?.[2])];
const layerOf = (node: Node[]) => String(first(node, 'layer')?.[1] ?? '');

// --------------------------------------------------------------- the board

const COLORS = { board: 0x1a6b3c, copper: 0xc87533, silk: 0xf0f0e0, hole: 0x222222 };
/** Millimetres. */
const THICKNESS = 1.6;

const material = (color: number, roughness: number, metalness = 0) => new THREE.MeshStandardMaterial({ color, roughness, metalness });

function rounded(width: number, height: number, radius: number): THREE.Shape {
  const [x, y] = [-width / 2, -height / 2];
  const shape = new THREE.Shape();
  shape.moveTo(x + radius, y);
  shape.lineTo(x + width - radius, y);
  shape.quadraticCurveTo(x + width, y, x + width, y + radius);
  shape.lineTo(x + width, y + height - radius);
  shape.quadraticCurveTo(x + width, y + height, x + width - radius, y + height);
  shape.lineTo(x + radius, y + height);
  shape.quadraticCurveTo(x, y + height, x, y + height - radius);
  shape.lineTo(x, y + radius);
  shape.quadraticCurveTo(x, y, x + radius, y);
  return shape;
}

function padShape(pad: Node[], width: number, height: number): THREE.BufferGeometry {
  const kind = pad[3];
  if (kind === 'circle') return new THREE.CylinderGeometry(width / 2, width / 2, 0.04, 32);
  if (kind !== 'oval' && kind !== 'roundrect') return new THREE.BoxGeometry(width, 0.04, height);
  const ratio = kind === 'oval' ? 0.5 : number(first(pad, 'roundrect_rratio')?.[1]) || 0.25;
  const shape = new THREE.ExtrudeGeometry(rounded(width, height, Math.min(width, height) * ratio), { depth: 0.04, bevelEnabled: false });
  return shape.rotateX(-Math.PI / 2);
}

/** Points on the arc from *start* through *middle* to *end*. */
function arc(start: [number, number], middle: [number, number], end: [number, number]): [number, number][] {
  const [[ax, ay], [bx, by], [cx, cy]] = [start, middle, end];
  const twice = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by));
  if (Math.abs(twice) < 1e-9) return [start, end];
  const [a, b, c] = [ax * ax + ay * ay, bx * bx + by * by, cx * cx + cy * cy];
  const x = (a * (by - cy) + b * (cy - ay) + c * (ay - by)) / twice;
  const y = (a * (cx - bx) + b * (ax - cx) + c * (bx - ax)) / twice;
  const [from, over, to] = [start, middle, end].map(([px, py]) => Math.atan2(py - y, px - x));
  const round = (angle: number) => (angle + 4 * Math.PI) % (2 * Math.PI);
  const sweep = round(over - from) < round(to - from) ? round(to - from) : round(to - from) - 2 * Math.PI;
  const radius = Math.hypot(ax - x, ay - y);
  const steps = Math.max(2, Math.ceil(Math.abs(sweep) * 8));
  return Array.from({ length: steps + 1 }, (_, step) => {
    const angle = from + sweep * step / steps;
    return [x + radius * Math.cos(angle), y + radius * Math.sin(angle)];
  });
}

/** A piece of board with the pads and the printed lines of *footprint*. */
function board(footprint: string): THREE.Group {
  const group = new THREE.Group();
  const top = parse(footprint);
  const tree = first(top, 'footprint') ?? first(top, 'module');
  if (!tree) return group;
  const area = new THREE.Box2();
  const add = (geometry: THREE.BufferGeometry, look: THREE.Material, x: number, y: number, z: number, turn = 0) => {
    const mesh = new THREE.Mesh(geometry, look);
    mesh.position.set(x, z, y);
    mesh.rotation.y = turn;
    mesh.receiveShadow = true;
    group.add(mesh);
    return mesh;
  };
  const cover = (...points: [number, number][]) => points.forEach(([x, y]) => area.expandByPoint(new THREE.Vector2(x, y)));

  const [copper, silk, hole] = [material(COLORS.copper, 0.3, 0.7), material(COLORS.silk, 0.8), material(COLORS.hole, 0.9)];
  for (const pad of all(tree, 'pad')) {
    const place = first(pad, 'at');
    const [x, y] = point(place);
    const [width, height] = point(first(pad, 'size'));
    if (!width || !height) continue;
    const turn = number(place?.[3]) * Math.PI / 180;
    const [across, up] = [Math.abs(Math.cos(turn)), Math.abs(Math.sin(turn))];
    const [half, tall] = [(width * across + height * up) / 2, (width * up + height * across) / 2];
    cover([x - half, y - tall], [x + half, y + tall]);
    add(padShape(pad, width, height), copper, x, y, 0.02, turn);
    const size = number(first(pad, 'drill')?.slice(1).find(node => number(node) > 0));
    if (size) add(new THREE.CylinderGeometry(size / 2, size / 2, THICKNESS + 0.1, 24), hole, x, y, -THICKNESS / 2);
  }
  const print = (points: [number, number][]) => points.slice(1).forEach((end, index) => {
    const start = points[index];
    const length = Math.hypot(end[0] - start[0], end[1] - start[1]);
    if (length < 0.01) return;
    add(
      new THREE.BoxGeometry(length, 0.02, 0.12), silk, (start[0] + end[0]) / 2, (start[1] + end[1]) / 2, 0.01,
      -Math.atan2(end[1] - start[1], end[0] - start[0]),
    );
  });
  for (const line of [...all(tree, 'fp_line'), ...all(tree, 'fp_arc')]) {
    const layer = layerOf(line);
    const [start, middle, end] = [point(first(line, 'start')), first(line, 'mid'), point(first(line, 'end'))];
    if (/SilkS|CrtYd/.test(layer)) cover(start, end);
    if (layer.includes('SilkS')) print(middle ? arc(start, point(middle), end) : line[0] === 'fp_line' ? [start, end] : []);
  }
  for (const area of all(tree, 'fp_poly')) {
    if (!layerOf(area).includes('SilkS')) continue;
    const corners = all(first(area, 'pts') ?? [], 'xy').map(point);
    if (corners.length > 2) print([...corners, corners[0]]);
  }
  for (const box of all(tree, 'fp_rect')) cover(point(first(box, 'start')), point(first(box, 'end')));
  for (const circle of all(tree, 'fp_circle')) {
    if (!layerOf(circle).includes('SilkS')) continue;
    const [center, end] = [point(first(circle, 'center')), point(first(circle, 'end'))];
    const radius = Math.hypot(end[0] - center[0], end[1] - center[1]);
    add(new THREE.TorusGeometry(radius, 0.06, 6, 48), silk, center[0], center[1], 0.01).rotation.x = -Math.PI / 2;
  }

  if (!area.isEmpty()) {
    const [size, center] = [area.expandByScalar(1.5).getSize(new THREE.Vector2()), area.getCenter(new THREE.Vector2())];
    add(new THREE.BoxGeometry(size.x, THICKNESS, size.y), material(COLORS.board, 0.6, 0.05), center.x, center.y, -THICKNESS / 2);
  }
  return group;
}

// --------------------------------------------------------------- the model

/** Red, green and blue from 0 to 1. */
type Rgb = [number, number, number];

interface WorkerMesh {
  position?: Float32Array;
  normal?: Float32Array;
  index?: Uint32Array;
  color: Rgb | null;
  /** Runs of triangles, from the first to the last one. */
  faces: { first: number; last: number; color: Rgb | null }[];
}

let worker: Worker | null = null;
let asked = 0;

/** Read a STEP file, which takes seconds, without holding up the page. */
function readStep(content: string): Promise<THREE.Group> {
  worker ??= new Worker(new URL('../../workers/stepParser.worker.ts', import.meta.url), { type: 'module' });
  const reader = worker;
  const id = ++asked;
  return new Promise((resolve, reject) => {
    const answer = ({ data }: MessageEvent<{ id: number; error?: string; meshes?: WorkerMesh[] }>) => {
      if (data.id !== id) return;
      reader.removeEventListener('message', answer);
      if (data.error || !data.meshes) reject(new Error(data.error ?? 'There is nothing in this 3D model.'));
      else resolve(model(data.meshes));
    };
    reader.addEventListener('message', answer);
    reader.postMessage({ id, b64: content });
  });
}

function model(meshes: WorkerMesh[]): THREE.Group {
  const group = new THREE.Group();
  const looks = new Map<string, THREE.Material>();
  const look = (color: Rgb) => {
    const key = color.join();
    if (!looks.has(key)) {
      // Light grey is most likely the metal of the pins.
      const metal = Math.min(...color) > 0.3 && Math.max(...color) < 0.8 && Math.max(...color) - Math.min(...color) < 0.15;
      looks.set(key, new THREE.MeshStandardMaterial({
        color: new THREE.Color(...color), side: THREE.DoubleSide, metalness: metal ? 0.4 : 0.1, roughness: metal ? 0.35 : 0.6,
      }));
    }
    return looks.get(key)!;
  };
  for (const { position, normal, index, color, faces } of meshes) {
    const geometry = new THREE.BufferGeometry();
    if (position) geometry.setAttribute('position', new THREE.Float32BufferAttribute(position, 3));
    if (normal) geometry.setAttribute('normal', new THREE.Float32BufferAttribute(normal, 3));
    // Faces of one color are drawn at once. Some connectors have thousands of them.
    const byLook = new Map<THREE.Material, Uint32Array[]>();
    const whole = color ?? [0.27, 0.27, 0.27];
    for (const face of index && faces.some(({ color: own }) => own) ? faces : []) {
      const one = look(face.color ?? whole);
      if (!byLook.has(one)) byLook.set(one, []);
      byLook.get(one)!.push(index!.subarray(face.first * 3, (face.last + 1) * 3));
    }
    let used = 0;
    const sorted = new Uint32Array(index?.length ?? 0);
    [...byLook.values()].forEach((runs, number) => {
      const start = used;
      for (const run of runs) {
        sorted.set(run, used);
        used += run.length;
      }
      geometry.addGroup(start, used - start, number);
    });
    if (index) geometry.setIndex(new THREE.BufferAttribute(byLook.size ? sorted.subarray(0, used) : index, 1));
    if (!normal) geometry.computeVertexNormals();
    const mesh = new THREE.Mesh(geometry, byLook.size ? [...byLook.keys()] : look(whole));
    mesh.castShadow = mesh.receiveShadow = true;
    group.add(mesh);
  }
  return group;
}

// --------------------------------------------------------------- the scene

function forget(object: THREE.Object3D | null) {
  object?.removeFromParent();
  object?.traverse((part) => {
    if (!(part instanceof THREE.Mesh)) return;
    part.geometry.dispose();
    for (const material of [part.material].flat()) material.dispose();
  });
}

export class ModelScene {
  private renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  private scene = new THREE.Scene();
  private camera = new THREE.PerspectiveCamera(35, 1, 0.01, 5_000);
  private controls: OrbitControls;
  private sizes: ResizeObserver;
  private board: THREE.Group | null = null;
  /** Turns KiCad's models, whose Z points up, and has the part's own place in it. */
  private stand = new THREE.Group();
  private placed = new THREE.Group();
  private step = '';
  private waiting = 0;

  constructor(private area: HTMLElement, canZoom: boolean) {
    const { renderer, scene, camera } = this;
    renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    renderer.shadowMap.enabled = true;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.7;
    area.append(renderer.domElement);
    scene.add(new THREE.HemisphereLight(0xffffff, 0x8a8a8a, 1.6));
    for (const [x, y, z, strength] of [[40, 80, 60, 1.8], [-30, 40, -20, 0.8], [0, 10, -60, 0.5]]) {
      const light = new THREE.DirectionalLight(0xffffff, strength);
      light.position.set(x, y, z);
      if (strength > 1) {
        light.castShadow = true;
        light.shadow.mapSize.set(1024, 1024);
        light.shadow.bias = -0.002;
        Object.assign(light.shadow.camera, { left: -50, right: 50, top: 50, bottom: -50, far: 500 });
      }
      scene.add(light);
    }
    this.stand.rotation.x = -Math.PI / 2;
    this.stand.add(this.placed);
    scene.add(this.stand);
    this.controls = new OrbitControls(camera, renderer.domElement);
    this.controls.enableZoom = this.controls.enablePan = canZoom;
    this.controls.addEventListener('change', this.draw);
    this.sizes = new ResizeObserver(this.resize);
    this.sizes.observe(area);
  }

  private draw = () => {
    if (this.waiting) return;
    this.waiting = requestAnimationFrame(() => {
      this.waiting = 0;
      this.renderer.render(this.scene, this.camera);
    });
  };

  private resize = () => {
    const { clientWidth: width, clientHeight: height } = this.area;
    if (!width || !height) return;
    this.renderer.setSize(width, height);
    this.camera.aspect = width / height;
    this.camera.updateProjectionMatrix();
    this.draw();
  };

  /** Show a footprint and the 3D model on it.  *step* is a STEP file as base64. */
  async show(step: string, footprint: string) {
    forget(this.board);
    this.board = board(footprint);
    this.scene.add(this.board);
    if (step !== this.step) {
      this.step = step;
      const read = step ? await readStep(step) : null;
      if (step !== this.step) return;
      forget(this.placed.children[0] ?? null);
      if (read) this.placed.add(read);
    }
    this.fit();
  }

  /** Move, turn and scale the model as KiCad does: it turns clockwise, first around X. */
  place(offset: Point3, rotate: Point3, scale: Point3) {
    const [x, y, z] = rotate.map(angle => -angle * Math.PI / 180);
    this.placed.position.set(...offset);
    this.placed.rotation.set(x, y, z, 'ZYX');
    this.placed.scale.set(...scale);
    this.draw();
  }

  /** Look at all of it from the front, a little from above. */
  fit() {
    const box = new THREE.Box3().setFromObject(this.stand).union(new THREE.Box3().setFromObject(this.board!));
    if (box.isEmpty()) return;
    const ball = box.getBoundingSphere(new THREE.Sphere());
    const narrow = Math.min(1, this.camera.aspect);
    const distance = ball.radius / Math.sin(this.camera.fov * Math.PI / 360) / narrow;
    this.camera.position.copy(ball.center).addScaledVector(new THREE.Vector3(0.42, 0.62, 0.66).normalize(), distance);
    this.camera.near = distance / 100;
    this.camera.far = distance * 10;
    this.camera.updateProjectionMatrix();
    this.controls.target.copy(ball.center);
    this.controls.update();
    this.draw();
  }

  dispose() {
    cancelAnimationFrame(this.waiting);
    this.sizes.disconnect();
    this.controls.dispose();
    forget(this.board);
    forget(this.stand);
    this.renderer.dispose();
    this.renderer.domElement.remove();
  }
}
