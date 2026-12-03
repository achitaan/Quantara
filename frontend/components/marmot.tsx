"use client";
import { useEffect, useRef, useState } from "react";
import type {
  AnimationClip,
  AnimationMixer,
  Matrix4,
  Mesh,
  Object3D,
  OrthographicCamera,
  Quaternion,
  Vector3,
} from "three";
import {
  easeGaze,
  gazeAngles,
  gazeDistance,
  noGaze,
  scaleGaze,
  type Gaze,
  type GazeTarget,
} from "@/lib/gaze";

export type Pose =
  | "Welcome"
  | "Research"
  | "Ready"
  | "Listening"
  | "Presenting"
  | "Alert"
  | "Resting"
  | "Wave"
  | "EarFlick"
  | "Nod";
export type MarmotSize = "stage" | "thread" | "nav";

type Three = typeof import("three");
type Extent = { minX: number; maxX: number; minY: number; maxY: number };

// Empty space kept around the fitted figure, as a fraction of the framed size.
const MARGIN: Record<MarmotSize, number> = {
  stage: 0.06,
  thread: 0.04,
  nav: 0.05,
};
// The nav marmot is tiny, so a higher pixel ratio is cheap and keeps it sharp.
const PIXEL_CAP: Record<MarmotSize, number> = {
  stage: 1.75,
  thread: 1.75,
  nav: 3,
};
// Nav shows head and shoulders: the head's extent plus this fraction of its
// height below the chin.
const SHOULDERS = 0.3;
// Clips that play once and hold their last key instead of looping. The three
// reactions (Wave, EarFlick, Nod) end where they began, so holding is invisible.
const HOLD = new Set<string>([
  "Presenting",
  "Alert",
  "Wave",
  "EarFlick",
  "Nod",
]);
// Gestures and the arrival poses already move the head themselves, so the
// head follows the gaze less strongly while they play.
const GAZE_STRENGTH: Partial<Record<Pose, number>> = {
  Presenting: 0.7,
  Alert: 0.7,
  Wave: 0.5,
  EarFlick: 0.4,
  Welcome: 0.8,
};
// The pointer counts as gone after this long without moving.
const POINTER_IDLE_MS = 4000;
// Used until the model has loaded and been measured (view-space units).
const FALLBACK: Extent = { minX: -1.2, maxX: 1.2, minY: -1.65, maxY: 1.65 };
const SAMPLES = 6;

const emptyExtent = (): Extent => ({
  minX: Infinity,
  maxX: -Infinity,
  minY: Infinity,
  maxY: -Infinity,
});

// Measures the figure in camera space (so the ortho camera can be fitted to it)
// over the rest pose and SAMPLES points of every clip. `head` is the extent of
// the Head subtree only, extended downwards to include the shoulders.
function measure(
  T: Three,
  root: Object3D,
  camera: OrthographicCamera,
  clips: AnimationClip[],
) {
  const meshes: Mesh[] = [];
  root.traverse((o) => {
    if ((o as Mesh).isMesh) meshes.push(o as Mesh);
  });
  const headNode = root.getObjectByName("Head");
  const inHead = new Set<Object3D>();
  headNode?.traverse((o) => inHead.add(o));
  const saved: [Object3D, Vector3, Quaternion, Vector3][] = [];
  root.traverse((o) =>
    saved.push([o, o.position.clone(), o.quaternion.clone(), o.scale.clone()]),
  );
  const full = emptyExtent();
  const head = emptyExtent();
  const m: Matrix4 = new T.Matrix4();
  camera.updateMatrixWorld(true);
  const take = () => {
    root.updateMatrixWorld(true);
    for (const mesh of meshes) {
      const position = mesh.geometry.getAttribute("position");
      if (!position) continue;
      const e = m.multiplyMatrices(
        camera.matrixWorldInverse,
        mesh.matrixWorld,
      ).elements;
      const isHead = inHead.has(mesh);
      for (let i = 0; i < position.count; i++) {
        const x = position.getX(i),
          y = position.getY(i),
          z = position.getZ(i);
        const vx = e[0] * x + e[4] * y + e[8] * z + e[12];
        const vy = e[1] * x + e[5] * y + e[9] * z + e[13];
        if (vx < full.minX) full.minX = vx;
        if (vx > full.maxX) full.maxX = vx;
        if (vy < full.minY) full.minY = vy;
        if (vy > full.maxY) full.maxY = vy;
        if (isHead) {
          if (vx < head.minX) head.minX = vx;
          if (vx > head.maxX) head.maxX = vx;
          if (vy < head.minY) head.minY = vy;
          if (vy > head.maxY) head.maxY = vy;
        }
      }
    }
  };
  try {
    take();
    const probe = new T.AnimationMixer(root);
    for (const clip of clips) {
      probe.clipAction(clip).play();
      for (let i = 0; i <= SAMPLES; i++) {
        // Stay just inside the end: a looping action wraps t = duration to 0.
        probe.setTime(clip.duration * Math.min(i / SAMPLES, 0.999));
        take();
      }
      probe.stopAllAction();
    }
    probe.uncacheRoot(root);
  } finally {
    for (const [o, p, q, s] of saved) {
      o.position.copy(p);
      o.quaternion.copy(q);
      o.scale.copy(s);
    }
    root.updateMatrixWorld(true);
  }
  if (!Number.isFinite(full.minX)) return null;
  let crop: Extent | null = null;
  if (Number.isFinite(head.minX)) {
    crop = { ...head, minY: head.minY - (head.maxY - head.minY) * SHOULDERS };
  }
  return { full, crop };
}

// Fits the ortho camera around `box` so the whole box is visible and centred
// at the given container aspect ratio, with `margin` of empty space.
function fit(
  camera: OrthographicCamera,
  box: Extent,
  aspect: number,
  margin: number,
) {
  const cx = (box.minX + box.maxX) / 2,
    cy = (box.minY + box.maxY) / 2;
  const half =
    Math.max((box.maxY - box.minY) / 2, (box.maxX - box.minX) / 2 / aspect) *
    (1 + margin);
  camera.left = cx - half * aspect;
  camera.right = cx + half * aspect;
  camera.top = cy + half;
  camera.bottom = cy - half;
  camera.updateProjectionMatrix();
}

export function Marmot({
  pose,
  small = false,
  size,
  gaze = "none",
  decorative = false,
}: {
  pose: Pose;
  /** @deprecated Use `size="thread"`. Kept so existing callers keep working. */
  small?: boolean;
  size?: MarmotSize;
  /**
   * What the head follows. `pointer` follows the mouse on a screen that has
   * one, `composer` looks at the message box, `none` leaves the head to the
   * animation. Who decides is `lib/mascot-state.ts`.
   */
  gaze?: GazeTarget;
  /** Hides the figure from assistive technology, when a button names it. */
  decorative?: boolean;
}) {
  const resolved: MarmotSize = size ?? (small ? "thread" : "stage");
  const host = useRef<HTMLDivElement>(null);
  const changePose = useRef<(p: Pose) => void>(() => {});
  const refit = useRef<() => void>(() => {});
  const poseRef = useRef(pose);
  const gazeRef = useRef(gaze);
  const sizeRef = useRef(resolved);
  const [ready, setReady] = useState(false);
  useEffect(() => {
    poseRef.current = pose;
    changePose.current(pose);
  }, [pose]);
  useEffect(() => {
    gazeRef.current = gaze;
  }, [gaze]);
  // Changing size re-frames the existing renderer; it never reloads the model.
  useEffect(() => {
    sizeRef.current = resolved;
    refit.current();
  }, [resolved]);
  useEffect(() => {
    const container = host.current;
    if (!container) return;
    const preference = matchMedia("(prefers-reduced-motion: reduce)");
    let disposed = false;
    let generation = 0;
    let cleanup = () => {};
    async function load() {
      const ticket = ++generation;
      cleanup();
      cleanup = () => {};
      setReady(false);
      if (preference.matches || !container) return;
      const [T, { GLTFLoader }] = await Promise.all([
        import("three"),
        import("three/examples/jsm/loaders/GLTFLoader.js"),
      ]);
      if (disposed || ticket !== generation) return;
      const canvas = document.createElement("canvas");
      const gl = canvas.getContext("webgl2", {
        alpha: true,
        antialias: true,
        powerPreference: "low-power",
      });
      if (!gl) return;
      const renderer = new T.WebGLRenderer({
        canvas,
        context: gl,
        alpha: true,
        antialias: true,
      });
      renderer.setPixelRatio(
        Math.min(devicePixelRatio, PIXEL_CAP[sizeRef.current]),
      );
      renderer.setClearColor(0x000000, 0);
      renderer.toneMapping = T.ACESFilmicToneMapping;
      renderer.toneMappingExposure = 1.18;
      const scene = new T.Scene();
      const camera = new T.OrthographicCamera(-2, 2, 1.72, -1.72, 0.1, 20);
      camera.position.set(2.1, 2.65, 7.1);
      camera.lookAt(0, 1.55, 0);
      scene.add(new T.HemisphereLight(0xfff4dc, 0xb9bcac, 1.9));
      const key = new T.DirectionalLight(0xffedcc, 3.15);
      key.position.set(-3, 5, 4);
      scene.add(key);
      const rim = new T.DirectionalLight(0xffe0b2, 2.25);
      rim.position.set(2, 4, -3);
      scene.add(rim);
      let frame = 0;
      let visible = true;
      let previous = 0;
      // Something changed that the loop cannot see by itself (a new pose).
      let dirty = true;
      let mixer: AnimationMixer | undefined;
      let head: Object3D | undefined;
      let bounds: { full: Extent; crop: Extent | null } = {
        full: FALLBACK,
        crop: null,
      };
      // Where the pointer last was; only a mouse or pen counts.
      let pointer: { x: number; y: number; at: number } | null = null;
      let gazeNow: Gaze = noGaze;
      const turn = new T.Euler();
      const offset = new T.Quaternion();
      const resize = () => {
        const width = container.clientWidth,
          height = container.clientHeight;
        if (!width || !height) return;
        const kind = sizeRef.current;
        renderer.setPixelRatio(Math.min(devicePixelRatio, PIXEL_CAP[kind]));
        fit(
          camera,
          kind === "nav" ? (bounds.crop ?? bounds.full) : bounds.full,
          width / height,
          MARGIN[kind],
        );
        renderer.setSize(width, height, false);
        // Resizing clears the canvas; redraw straight away.
        if (mixer) renderer.render(scene, camera);
      };
      // Where the head should point right now, as angles on top of the clip.
      const gazeTarget = (name: Pose): Gaze => {
        const mode = gazeRef.current;
        if (!head || mode === "none") return noGaze;
        let at: { x: number; y: number } | null = null;
        if (mode === "composer") {
          const box = document
            .getElementById("ask-input")
            ?.getBoundingClientRect();
          if (box)
            at = { x: box.left + box.width / 2, y: box.top + box.height / 2 };
        } else if (
          pointer &&
          performance.now() - pointer.at < POINTER_IDLE_MS
        ) {
          at = pointer;
        }
        if (!at) return noGaze;
        const rect = container.getBoundingClientRect();
        const from = {
          x: rect.left + rect.width / 2,
          y: rect.top + rect.height * 0.4,
        };
        return scaleGaze(gazeAngles(from, at), GAZE_STRENGTH[name] ?? 1);
      };
      let currentName: Pose = poseRef.current;
      let current: import("three").AnimationAction | undefined;
      const animate = (time: number) => {
        if (disposed || ticket !== generation || !visible || document.hidden)
          return;
        frame = requestAnimationFrame(animate);
        if (time - previous < 33) return;
        const dt = Math.min((time - previous) / 1000, 0.08);
        previous = time;
        const wanted = gazeTarget(currentName);
        const before = gazeNow;
        gazeNow =
          gazeDistance(gazeNow, wanted) < 0.002
            ? wanted
            : easeGaze(gazeNow, wanted, dt);
        const turning = gazeDistance(before, gazeNow) > 0;
        // A finished one-shot pose with a head that is not moving has nothing
        // new to draw, so the frame is skipped.
        const still =
          !!current?.paused && current.getEffectiveWeight() >= 0.999;
        if (still && !turning && !dirty) return;
        dirty = false;
        mixer?.update(dt);
        // The clip writes the head's rotation every update, so the gaze is
        // added afterwards and never accumulates.
        if (head && gazeDistance(gazeNow, noGaze) > 0) {
          turn.set(gazeNow.pitch, gazeNow.yaw, gazeNow.roll);
          head.quaternion.multiply(offset.setFromEuler(turn));
        }
        renderer.render(scene, camera);
      };
      function restart() {
        cancelAnimationFrame(frame);
        previous = performance.now();
        dirty = true;
        frame = requestAnimationFrame(animate);
      }
      const observer = new IntersectionObserver(([entry]) => {
        visible = entry.isIntersecting;
        restart();
      });
      const observed = new ResizeObserver(resize);
      observed.observe(container);
      observer.observe(container);
      const lost = (e: Event) => {
        e.preventDefault();
        setReady(false);
        cancelAnimationFrame(frame);
      };
      const onMove = (e: PointerEvent) => {
        if (e.pointerType === "touch") return;
        pointer = { x: e.clientX, y: e.clientY, at: performance.now() };
      };
      const onLeave = () => {
        pointer = null;
      };
      canvas.addEventListener("webglcontextlost", lost);
      document.addEventListener("visibilitychange", restart);
      window.addEventListener("pointermove", onMove, { passive: true });
      document.documentElement.addEventListener("mouseleave", onLeave);
      container.appendChild(canvas);
      resize();
      function disposeModel(model: Object3D) {
        model.traverse((obj) => {
          if (obj instanceof T.Mesh) {
            obj.geometry.dispose();
            for (const m of Array.isArray(obj.material)
              ? obj.material
              : [obj.material])
              m.dispose();
          }
        });
      }
      cleanup = () => {
        cancelAnimationFrame(frame);
        observer.disconnect();
        observed.disconnect();
        canvas.removeEventListener("webglcontextlost", lost);
        document.removeEventListener("visibilitychange", restart);
        window.removeEventListener("pointermove", onMove);
        document.documentElement.removeEventListener("mouseleave", onLeave);
        changePose.current = () => {};
        refit.current = () => {};
        mixer?.stopAllAction();
        disposeModel(scene);
        renderer.dispose();
        renderer.forceContextLoss();
        canvas.remove();
      };
      const gltf = await new GLTFLoader().loadAsync("/marmot/field-marmot.glb");
      if (disposed || ticket !== generation) {
        disposeModel(gltf.scene);
        return;
      }
      scene.add(gltf.scene);
      head = gltf.scene.getObjectByName("Head") ?? undefined;
      // Frame the figure from its real extent over every clip, not by guesswork.
      bounds = measure(T, gltf.scene, camera, gltf.animations) ?? bounds;
      mixer = new T.AnimationMixer(gltf.scene);
      changePose.current = (name) => {
        const clip = T.AnimationClip.findByName(gltf.animations, name);
        if (!clip || !mixer) return;
        const next = mixer.clipAction(clip);
        currentName = name;
        dirty = true;
        if (next === current) return;
        // Gestures play once and hold their last key; the rest loop.
        if (HOLD.has(name)) {
          next.setLoop(T.LoopOnce, 1);
          next.clampWhenFinished = true;
        } else {
          next.setLoop(T.LoopRepeat, Infinity);
          next.clampWhenFinished = false;
        }
        next.reset().fadeIn(0.25).play();
        current?.fadeOut(0.25);
        current = next;
      };
      refit.current = resize;
      changePose.current(poseRef.current);
      resize();
      renderer.render(scene, camera);
      setReady(true);
      restart();
    }
    const start = () => {
      void load().catch(() => {
        if (!disposed) setReady(false);
      });
    };
    start();
    preference.addEventListener("change", start);
    return () => {
      disposed = true;
      generation++;
      preference.removeEventListener("change", start);
      cleanup();
    };
  }, []);
  return (
    <div
      ref={host}
      className={
        "marmot-view" +
        (resolved === "thread" ? " small" : "") +
        (resolved === "nav" ? " nav" : "")
      }
      {...(decorative
        ? { "aria-hidden": true }
        : {
            role: "img",
            "aria-label": "Quantara’s alpine marmot in a teal field vest",
          })}
      data-renderer={ready ? "3d" : "portrait"}
      data-pose={pose}
    >
      {!ready && <img src="/marmot/portrait.webp" alt="" />}
    </div>
  );
}
