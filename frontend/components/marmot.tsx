"use client";
import { useEffect, useRef, useState } from "react";

export type Pose = "Welcome" | "Research" | "Ready";

export function Marmot({
  pose,
  small = false,
}: {
  pose: Pose;
  small?: boolean;
}) {
  const host = useRef<HTMLDivElement>(null);
  const changePose = useRef<(p: Pose) => void>(() => {});
  const poseRef = useRef(pose);
  const [ready, setReady] = useState(false);
  useEffect(() => {
    poseRef.current = pose;
    changePose.current(pose);
  }, [pose]);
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
      renderer.setPixelRatio(Math.min(devicePixelRatio, 1.75));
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
      let mixer: import("three").AnimationMixer | undefined;
      const resize = () => {
        const width = container.clientWidth,
          height = container.clientHeight;
        if (!width || !height) return;
        const extent = small ? 1.55 : 1.68;
        camera.left = (-extent * width) / height;
        camera.right = -camera.left;
        camera.top = extent;
        camera.bottom = -extent;
        camera.updateProjectionMatrix();
        renderer.setSize(width, height, false);
      };
      const animate = (time: number) => {
        if (disposed || ticket !== generation || !visible || document.hidden)
          return;
        frame = requestAnimationFrame(animate);
        if (time - previous < 33) return;
        mixer?.update(Math.min((time - previous) / 1000, 0.08));
        previous = time;
        renderer.render(scene, camera);
      };
      function restart() {
        cancelAnimationFrame(frame);
        previous = performance.now();
        frame = requestAnimationFrame(animate);
      }
      const observer = new IntersectionObserver(([entry]) => {
        visible = entry.isIntersecting;
        restart();
      });
      const size = new ResizeObserver(resize);
      size.observe(container);
      observer.observe(container);
      const lost = (e: Event) => {
        e.preventDefault();
        setReady(false);
        cancelAnimationFrame(frame);
      };
      canvas.addEventListener("webglcontextlost", lost);
      document.addEventListener("visibilitychange", restart);
      container.appendChild(canvas);
      resize();
      function disposeModel(model: import("three").Object3D) {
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
        size.disconnect();
        canvas.removeEventListener("webglcontextlost", lost);
        document.removeEventListener("visibilitychange", restart);
        changePose.current = () => {};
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
      mixer = new T.AnimationMixer(gltf.scene);
      let current: import("three").AnimationAction | undefined;
      changePose.current = (name) => {
        const clip = T.AnimationClip.findByName(gltf.animations, name);
        if (!clip || !mixer) return;
        const next = mixer.clipAction(clip);
        if (next === current) return;
        next.reset().fadeIn(0.25).play();
        current?.fadeOut(0.25);
        current = next;
      };
      changePose.current(poseRef.current);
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
  }, [small]);
  return (
    <div
      ref={host}
      className={"marmot-view" + (small ? " small" : "")}
      role="img"
      aria-label="Quantara’s alpine marmot in a teal field vest"
      data-renderer={ready ? "3d" : "portrait"}
    >
      {!ready && <img src="/marmot/portrait.webp" alt="" />}
    </div>
  );
}
