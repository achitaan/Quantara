// Original rigid-jointed character. Regenerate from frontend with node scripts/build-marmot.mjs.
import * as T from "three";
import { GLTFExporter } from "three/examples/jsm/exporters/GLTFExporter.js";
import { writeFile } from "node:fs/promises";

globalThis.FileReader = class {
  async readAsArrayBuffer(blob) {
    this.result = await blob.arrayBuffer();
    this.onloadend?.();
  }
};
const scene = new T.Scene();
function joint(name, parent, x, y, z) {
  const group = new T.Group();
  group.name = name;
  group.position.set(x, y, z);
  parent.add(group);
  return group;
}
const palette = {
  coat: 0xa85f38,
  darkFur: 0x70402e,
  paw: 0x865039,
  honey: 0xcf8b58,
  cream: 0xf2cda0,
  nose: 0x462e2a,
  eye: 0x281e1a,
  white: 0xfff6df,
  vest: 0x29665b,
  binding: 0x194c45,
  seam: 0x6e9581,
  brass: 0xe2b05c,
  leather: 0x805237,
  pages: 0xe9dbac,
  book: 0x9e4937,
};
const mats = Object.fromEntries(
  Object.entries(palette).map(([k, color]) => [
    k,
    new T.MeshStandardMaterial({
      color,
      roughness: k === "eye" ? 0.21 : 0.88,
      metalness: k === "brass" ? 0.35 : 0,
    }),
  ]),
);
const orb = new T.SphereGeometry(1, 32, 24);
function mesh(parent, name, geometry, mat, x, y, z, sx = 1, sy = 1, sz = 1) {
  const part = new T.Mesh(geometry, mats[mat]);
  part.name = name;
  part.position.set(x, y, z);
  part.scale.set(sx, sy, sz);
  parent.add(part);
  return part;
}
function ball(parent, name, mat, pos, size, tilt = 0) {
  const part = mesh(parent, name, orb, mat, ...pos, ...size);
  part.rotation.z = tilt;
  return part;
}
function line(parent, name, mat, coords, r) {
  const curve = new T.CatmullRomCurve3(coords.map((p) => new T.Vector3(...p)));
  return mesh(
    parent,
    name,
    new T.TubeGeometry(curve, 16, r, 8, false),
    mat,
    0,
    0,
    0,
  );
}
const body = joint("Torso", scene, 0, 0, 0);
ball(body, "Haunches", "coat", [0, 0.76, -0.03], [0.8, 0.68, 0.59]);
ball(body, "Pear shaped torso", "coat", [0, 1.13, 0], [0.73, 0.93, 0.55]);
ball(body, "Chest bib", "cream", [0, 1.35, 0.31], [0.45, 0.6, 0.22]);
const tail = joint("Tail", body, 0.48, 0.63, -0.31);
ball(
  tail,
  "Bushy short tail",
  "darkFur",
  [0.3, 0.05, -0.41],
  [0.29, 0.28, 0.52],
  -0.38,
);
for (const side of [-1, 1]) {
  ball(
    body,
    "Bent leg",
    "coat",
    [side * 0.58, 0.46, 0.04],
    [0.38, 0.47, 0.41],
    side * -0.18,
  );
  ball(
    body,
    "Hind foot",
    "darkFur",
    [side * 0.54, 0.2, 0.32],
    [0.31, 0.18, 0.43],
  );
  for (const d of [-1, 0, 1])
    ball(
      body,
      "Toe",
      "paw",
      [side * 0.54 + d * 0.13, 0.18, 0.61 - Math.abs(d) * 0.045],
      [0.1, 0.105, 0.14],
    );
}
// Tailored open-front waistcoat, with a curved hem and collar.
const profile = [
  [0.61, 0.64],
  [0.72, 0.74],
  [0.98, 0.78],
  [1.3, 0.75],
  [1.56, 0.67],
  [1.73, 0.51],
  [1.8, 0.37],
];
const positions = [],
  idx = [];
const ring = 48;
for (let i = 0; i < profile.length; i++) {
  const [y, r] = profile[i],
    gap = 0.23 + 0.31 * (i / (profile.length - 1)) ** 1.6;
  for (let j = 0; j <= ring; j++) {
    const theta = gap + ((Math.PI * 2 - 2 * gap) * j) / ring;
    positions.push(Math.sin(theta) * r, y, Math.cos(theta) * r * 0.83);
    if (i && j) {
      const b = i * (ring + 1) + j,
        a = b - ring - 1;
      idx.push(a - 1, a, b, a - 1, b, b - 1);
    }
  }
}
const vest = new T.BufferGeometry();
vest.setAttribute("position", new T.Float32BufferAttribute(positions, 3));
vest.setIndex(idx);
vest.computeVertexNormals();
mats.vest.side = T.DoubleSide;
mesh(body, "Field vest", vest, "vest", 0, 0, 0);
for (const sign of [-1, 1]) {
  const pts = profile.map(([y, r], i) => {
    const ang = 0.23 + 0.31 * (i / (profile.length - 1)) ** 1.6;
    return [sign * Math.sin(ang) * r, y, Math.cos(ang) * r * 0.83];
  });
  line(body, "Piped vest edge", "binding", pts, 0.026);
  const pocket = ball(
    body,
    "Patch pocket",
    "binding",
    [sign * 0.43, 1.01, 0.5],
    [0.16, 0.17, 0.035],
    sign * -0.08,
  );
  pocket.rotation.y = sign * 0.38;
  line(
    body,
    "Pocket welt",
    "seam",
    [
      [sign * 0.3, 1.08, 0.55],
      [sign * 0.43, 1.07, 0.56],
      [sign * 0.55, 1.09, 0.47],
    ],
    0.017,
  );
}
for (const y of [0.79, 1.03, 1.28])
  ball(body, "Brass snap", "brass", [0.21, y, 0.59], [0.037, 0.037, 0.022]);
const head = joint("Head", body, 0, 1.82, 0.01);
ball(head, "Rounded face", "coat", [0, 0.4, 0], [0.79, 0.68, 0.62]);
for (const sign of [-1, 1]) {
  const ear = joint(
    "Ear" + (sign < 0 ? "L" : "R"),
    head,
    sign * 0.58,
    0.83,
    -0.08,
  );
  ball(
    ear,
    "Ear rim",
    "darkFur",
    [0, 0, 0],
    [0.216, 0.245, 0.144],
    sign * -0.25,
  );
  ball(
    ear,
    "Ear fur",
    "honey",
    [0, 0.007, 0.093],
    [0.153, 0.171, 0.068],
    sign * -0.25,
  );
  ball(
    ear,
    "Ear bowl",
    "paw",
    [0, 0.007, 0.135],
    [0.101, 0.118, 0.039],
    sign * -0.25,
  );
  ball(
    head,
    "Cheek ruff",
    "honey",
    [sign * 0.47, 0.2, 0.27],
    [0.32, 0.28, 0.32],
    sign * 0.1,
  );
  ball(
    head,
    "Eye surround",
    "honey",
    [sign * 0.315, 0.53, 0.49],
    [0.162, 0.18, 0.105],
  );
  ball(
    head,
    "Dark eye",
    "eye",
    [sign * 0.304, 0.53, 0.568],
    [0.112, 0.138, 0.072],
  );
  ball(
    head,
    "Catchlight",
    "white",
    [sign * 0.304 - 0.027, 0.578, 0.63],
    [0.03, 0.035, 0.014],
  );
  line(
    head,
    "Eyebrow",
    "darkFur",
    [
      [sign * 0.19, 0.735, 0.463],
      [sign * 0.32, 0.762, 0.455],
      [sign * 0.442, 0.705, 0.393],
    ],
    0.031,
  );
}
ball(head, "Lower muzzle", "cream", [0, 0.086, 0.425], [0.41, 0.23, 0.26]);
ball(head, "Mouth", "nose", [0, 0.095, 0.65], [0.145, 0.093, 0.035]);
for (const s of [-1, 1]) {
  ball(
    head,
    "Incisor",
    "white",
    [s * 0.047, 0.068, 0.686],
    [0.046, 0.067, 0.026],
  );
  ball(
    head,
    "Muzzle pad",
    "cream",
    [s * 0.143, 0.214, 0.56],
    [0.252, 0.176, 0.18],
    s * -0.12,
  );
  for (const [x, y] of [
    [0.21, 0.23],
    [0.27, 0.2],
    [0.19, 0.17],
  ])
    ball(
      head,
      "Whisker follicle",
      "honey",
      [s * x, y, 0.73 - (x - 0.19) * 0.48],
      [0.015, 0.014, 0.01],
    );
}
ball(head, "Velvet nose", "nose", [0, 0.32, 0.693], [0.158, 0.095, 0.095]);
ball(head, "Nose glint", "paw", [-0.048, 0.357, 0.77], [0.04, 0.014, 0.009]);
for (const [x, tilt, h] of [
  [-0.15, 0.62, 0.16],
  [0.02, 0.38, 0.13],
  [0.14, 0.25, 0.095],
])
  ball(head, "Crown tuft", "coat", [x, 1.035, -0.075], [0.085, h, 0.078], tilt);
const arms = [];
for (const s of [-1, 1]) {
  const arm = joint(s < 0 ? "BookArm" : "FreeArm", body, s * 0.63, 1.52, 0.085);
  arms.push(arm);
  ball(
    arm,
    "Foreleg",
    "coat",
    [s * 0.06, -0.26, 0.12],
    [0.2, 0.36, 0.21],
    s * 0.17,
  );
  ball(arm, "Paw", "paw", [s * 0.035, -0.48, 0.235], [0.17, 0.19, 0.16]);
  for (const u of [-1, 0, 1])
    ball(
      arm,
      "Digit",
      "darkFur",
      [s * 0.035 + u * 0.068, -0.55, 0.325],
      [0.045, 0.065, 0.045],
    );
}
const book = joint("FieldNotebook", arms[0], 0.01, -0.39, 0.46);
book.rotation.set(-0.21, -0.14, -0.31);
book.scale.setScalar(1.22);
const box = new T.BoxGeometry(1, 1, 1);
mesh(book, "Sketchbook pages", box, "pages", 0, 0, 0, 0.275, 0.37, 0.066);
for (const z of [-0.042, 0.042])
  mesh(book, "Cloth cover", box, "book", 0, 0, z, 0.295, 0.39, 0.02);
mesh(book, "Notebook band", box, "brass", 0.065, 0, 0.057, 0.021, 0.38, 0.009);
function quat(name, times, angles) {
  const values = angles.flatMap(([x, y, z]) =>
    new T.Quaternion().setFromEuler(new T.Euler(x, y, z)).toArray(),
  );
  return new T.QuaternionKeyframeTrack(name + ".quaternion", times, values);
}
// Position / scale tracks; values are [x, y, z] triples.
function vec(name, prop, times, triples) {
  return new T.VectorKeyframeTrack(name + "." + prop, times, triples.flat());
}
// Seamless loop sampling: fn(p) is evaluated for p in [0, 1) and the final key
// is a copy of the first, so a looping clip never snaps when it repeats.
function cycle(duration, steps, fn) {
  const times = [],
    values = [];
  for (let i = 0; i <= steps; i++) {
    times.push(i === steps ? duration : (duration * i) / steps);
    values.push(i === steps ? values[0] : fn(i / steps));
  }
  return [times, values];
}
const quatCycle = (name, duration, steps, fn) =>
  quat(name, ...cycle(duration, steps, fn));
const vecCycle = (name, prop, duration, steps, fn) =>
  vec(name, prop, ...cycle(duration, steps, fn));
const TAU = Math.PI * 2;
// Rest transforms of joints that the newer clips move (see the joint() calls).
const earRest = { EarL: [-0.58, 0.83, -0.08], EarR: [0.58, 0.83, -0.08] };
const earSide = { EarL: -1, EarR: 1 };
const notebookRest = { position: [0.01, -0.39, 0.46] };
const raise = ([x, y, z], dy) => [x, y + dy, z];
// Notebook lift: up by dy and a little forward so it clears the paw.
const lift = ([x, y, z], dy) => [x, y + dy, z + 0.06];
const clips = [
  new T.AnimationClip("Welcome", 3.2, [
    quat(
      "Head",
      [0, 1, 2, 3.2],
      [
        [0, -0.08, 0],
        [-0.04, 0.11, -0.04],
        [0.025, 0.13, 0.03],
        [0, -0.08, 0],
      ],
    ),
    quat(
      "FreeArm",
      [0, 0.7, 1.2, 1.65, 2.15, 3.2],
      [
        [0, 0, 0],
        [-0.4, 0, 1.5],
        [-0.48, 0, 1.8],
        [-0.46, 0, 1.49],
        [-0.48, 0, 1.78],
        [0, 0, 0],
      ],
    ),
  ]),
  new T.AnimationClip("Research", 3.6, [
    quat(
      "Head",
      [0, 1.1, 2.6, 3.6],
      [
        [0.09, -0.22, 0.02],
        [0.23, -0.35, 0.06],
        [0.18, -0.27, 0.02],
        [0.09, -0.22, 0.02],
      ],
    ),
    quat(
      "BookArm",
      [0, 1, 2.5, 3.6],
      [
        [-0.65, 0, 0.2],
        [-0.94, 0, 0.29],
        [-0.88, 0, 0.25],
        [-0.65, 0, 0.2],
      ],
    ),
  ]),
  new T.AnimationClip("Ready", 5, [
    quat(
      "Head",
      [0, 2, 4, 5],
      [
        [0, 0, 0],
        [-0.05, 0.09, 0.02],
        [0.02, -0.07, -0.02],
        [0, 0, 0],
      ],
    ),
  ]),
  // User is typing: head turned and tilted toward the viewer, ears perked, small
  // steady motion. Loops seamlessly.
  new T.AnimationClip("Listening", 3.2, [
    quatCycle("Head", 3.2, 16, (p) => [
      -0.03 + 0.012 * Math.sin(TAU * p),
      0.2 + 0.025 * Math.sin(TAU * p + 1),
      0.09 + 0.014 * Math.sin(TAU * p),
    ]),
    ...["EarL", "EarR"].map((n, i) =>
      vecCycle(n, "position", 3.2, 16, (p) =>
        raise(earRest[n], 0.035 + 0.006 * Math.sin(TAU * p + i * 1.3)),
      ),
    ),
    vecCycle("Torso", "scale", 3.2, 16, (p) => [
      1,
      1 + 0.006 * Math.sin(TAU * p),
      1,
    ]),
  ]),
  // An answer has arrived: free arm opens outward, notebook lifts and turns
  // toward the viewer, then a gentle drift. Played once and held on the last key
  // (the component clamps it), so nothing snaps back.
  new T.AnimationClip("Presenting", 4.6, [
    quat(
      "Head",
      [0, 0.8, 1.8, 3.2, 4.6],
      [
        [0, 0, 0],
        [-0.03, 0.16, 0.03],
        [-0.01, 0.18, 0.02],
        [-0.04, 0.15, 0.04],
        [-0.02, 0.17, 0.03],
      ],
    ),
    quat(
      "FreeArm",
      [0, 0.8, 1.8, 3.2, 4.6],
      [
        [0, 0, 0],
        [-0.5, 0, 0.85],
        [-0.44, 0, 0.95],
        [-0.52, 0, 0.82],
        [-0.48, 0, 0.88],
      ],
    ),
    quat(
      "BookArm",
      [0, 0.8, 1.8, 3.2, 4.6],
      [
        [0, 0, 0],
        [-0.34, 0, 0.08],
        [-0.3, 0, 0.07],
        [-0.35, 0, 0.09],
        [-0.32, 0, 0.08],
      ],
    ),
    // FieldNotebook rests at rotation (-0.21, -0.14, -0.31), position
    // notebookRest.position; both tracks start from that rest transform.
    quat(
      "FieldNotebook",
      [0, 0.8, 1.8, 3.2, 4.6],
      [
        [-0.21, -0.14, -0.31],
        [-0.32, 0.08, -0.22],
        [-0.3, 0.12, -0.2],
        [-0.34, 0.06, -0.23],
        [-0.31, 0.1, -0.21],
      ],
    ),
    vec(
      "FieldNotebook",
      "position",
      [0, 0.8, 1.8, 3.2, 4.6],
      [
        notebookRest.position,
        lift(notebookRest.position, 0.06),
        lift(notebookRest.position, 0.07),
        lift(notebookRest.position, 0.05),
        lift(notebookRest.position, 0.06),
      ],
    ),
    ...["EarL", "EarR"].map((n) =>
      vec(
        n,
        "position",
        [0, 0.8, 4.6],
        [earRest[n], raise(earRest[n], 0.025), raise(earRest[n], 0.025)],
      ),
    ),
  ]),
  // Something needs attention: quick lift (0.35 s) with one small overshoot,
  // then a held upright stance. Played once and held (clamped by the component).
  new T.AnimationClip("Alert", 2.8, [
    quat(
      "Head",
      [0, 0.35, 0.7, 2.8],
      [
        [0, 0, 0],
        [-0.16, 0.14, 0.02],
        [-0.11, 0.1, 0.01],
        [-0.11, 0.1, 0.01],
      ],
    ),
    vec(
      "Torso",
      "scale",
      [0, 0.35, 0.7, 2.8],
      [
        [1, 1, 1],
        [0.985, 1.045, 0.985],
        [0.99, 1.028, 0.99],
        [0.99, 1.028, 0.99],
      ],
    ),
    ...["EarL", "EarR"].map((n) =>
      vec(
        n,
        "position",
        [0, 0.35, 0.7, 2.8],
        [
          earRest[n],
          raise(earRest[n], 0.07),
          raise(earRest[n], 0.055),
          raise(earRest[n], 0.055),
        ],
      ),
    ),
    quat(
      "BookArm",
      [0, 0.35, 0.7, 2.8],
      [
        [0, 0, 0],
        [-0.38, 0, 0.12],
        [-0.3, 0, 0.1],
        [-0.3, 0, 0.1],
      ],
    ),
    quat(
      "Tail",
      [0, 0.35, 0.7, 2.8],
      [
        [0, 0, 0],
        [0.4, 0, 0],
        [0.32, 0, 0],
        [0.32, 0, 0],
      ],
    ),
  ]),
  // Nothing has happened for a while: settled lower, head down, ears relaxed,
  // slow breathing. Loops seamlessly.
  new T.AnimationClip("Resting", 6.4, [
    vecCycle("Torso", "scale", 6.4, 16, (p) => [
      1.012 - 0.004 * Math.sin(TAU * p),
      0.962 + 0.014 * Math.sin(TAU * p),
      1.012 - 0.004 * Math.sin(TAU * p),
    ]),
    quatCycle("Head", 6.4, 16, (p) => [
      0.15 + 0.02 * Math.sin(TAU * p),
      -0.05,
      0.035,
    ]),
    ...["EarL", "EarR"].flatMap((n) => [
      vec(
        n,
        "position",
        [0, 6.4],
        [raise(earRest[n], -0.03), raise(earRest[n], -0.03)],
      ),
      quat(
        n,
        [0, 6.4],
        [
          [0, 0, -earSide[n] * 0.2],
          [0, 0, -earSide[n] * 0.2],
        ],
      ),
    ]),
    quatCycle("Tail", 6.4, 16, (p) => [0, 0.06 * Math.sin(TAU * p), 0]),
  ]),
  // Reactions to the person. Each starts and ends at the rest pose, plays once
  // (the component clamps it) and stays inside the range the Welcome clip
  // already covers, so the camera framing measured from the clips is unchanged.
  //
  // Wave: the free arm lifts and waves twice while the head turns to the viewer.
  new T.AnimationClip("Wave", 1.9, [
    quat(
      "Head",
      [0, 0.4, 1.3, 1.9],
      [
        [0, 0, 0],
        [-0.04, 0.2, 0.05],
        [-0.03, 0.18, 0.04],
        [0, 0, 0],
      ],
    ),
    quat(
      "FreeArm",
      [0, 0.35, 0.65, 0.95, 1.25, 1.6, 1.9],
      [
        [0, 0, 0],
        [-0.4, 0, 1.5],
        [-0.48, 0, 1.85],
        [-0.46, 0, 1.5],
        [-0.48, 0, 1.82],
        [-0.2, 0, 0.5],
        [0, 0, 0],
      ],
    ),
  ]),
  // EarFlick: both ears twitch, one just after the other, and the head tilts a
  // little as if something caught its attention.
  new T.AnimationClip("EarFlick", 1.5, [
    quat(
      "Head",
      [0, 0.3, 1, 1.5],
      [
        [0, 0, 0],
        [-0.03, 0.12, -0.1],
        [-0.02, 0.1, -0.08],
        [0, 0, 0],
      ],
    ),
    ...["EarL", "EarR"].flatMap((n, i) => {
      const s = earSide[n],
        d = i * 0.1;
      return [
        quat(
          n,
          [0, 0.15 + d, 0.3 + d, 0.45 + d, 0.6 + d, 1.5],
          [
            [0, 0, 0],
            [0, 0, s * 0.45],
            [0, 0, -s * 0.12],
            [0, 0, s * 0.35],
            [0, 0, 0],
            [0, 0, 0],
          ],
        ),
        vec(
          n,
          "position",
          [0, 0.15 + d, 0.6 + d, 1.5],
          [
            earRest[n],
            raise(earRest[n], 0.04),
            raise(earRest[n], 0.02),
            earRest[n],
          ],
        ),
      ];
    }),
  ]),
  // Nod: two small dips of the head, a quick acknowledgement that a message was
  // sent. The torso settles a hair with the first dip.
  new T.AnimationClip("Nod", 1.2, [
    quat(
      "Head",
      [0, 0.25, 0.5, 0.78, 1.2],
      [
        [0, 0, 0],
        [0.2, 0.08, 0],
        [-0.02, 0.08, 0],
        [0.15, 0.06, 0],
        [0, 0, 0],
      ],
    ),
    vec(
      "Torso",
      "scale",
      [0, 0.25, 0.6, 1.2],
      [
        [1, 1, 1],
        [1.004, 0.99, 1.004],
        [1, 1, 1],
        [1, 1, 1],
      ],
    ),
  ]),
];
const encoded = await new GLTFExporter().parseAsync(scene, {
  binary: true,
  animations: clips,
});
await writeFile(
  new URL("../public/marmot/field-marmot.glb", import.meta.url),
  new Uint8Array(encoded),
);
