//! Blend expression presets, gaze and blink state into the next renderable eye pose.

// Eye contours, blink timing and projection follow xupon-idle.html. Each contour has a start point
// and five cubic Bézier curves.
use super::{
    lerp,
    motion::{self, Motion, smooth},
};
use serde::Deserialize;
use std::{array, collections::BTreeMap, f32::consts::TAU};

mod contours;
use contours::{closed_contour, inset};

/// Fixed control points describing one eye outline.
pub(super) type Contour = [f32; 32];

/// Interpolate matching contour control points without changing their order.
pub(super) fn mix(a: &Contour, b: &Contour, weight: f32) -> Contour {
    array::from_fn(|i| lerp(a[i], b[i], weight))
}

/// Catalog entry defining a sustained facial expression.
#[derive(Clone, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Mood {
    heights: [f32; 16],
    seam: [f32; 3],
    depth: f32,
    entry: f32,
    blink_time: f32,
    look_time: f32,
    first_blink: Option<[f32; 2]>,
    blink_interval: Option<[f32; 2]>,
    double_blink_chance: Option<f32>,
}

/// A timed transient reaction layered over an expression.
#[derive(Deserialize)]
struct Reaction {
    base: String,
    cycle: f32,
    beats: Vec<[f32; 4]>,
    lids: [f32; 2],
    #[serde(default)]
    lift: f32,
    #[serde(default)]
    nod: f32,
    #[serde(default)]
    roll: f32,
}

impl Reaction {
    /// Evaluate the reaction's animation phase at its current age.
    fn beat(&self, age: f32) -> f32 {
        let phase = age % self.cycle;
        for &[start, rise, fall, strength] in &self.beats {
            let t = phase - start;
            if (0. ..rise).contains(&t) {
                return strength * smooth(t / rise);
            }
            if (rise..rise + fall).contains(&t) {
                return strength * (1. - smooth((t - rise) / fall));
            }
        }
        0.
    }
}

/// Combine catalog expression geometry with time-dependent motion.
struct Expression {
    tag: String,
    mood: Mood,
    reaction: Option<Reaction>,
    front: Contour,
    rear: Contour,
    shut: Contour,
    rear_shut: Contour,
}

impl Expression {
    /// Sample the expression's movement for the current age and gaze.
    fn motion(&self, age: f32, gaze: f32) -> Motion {
        if let Some(r) = &self.reaction {
            let beat = r.beat(age);
            Motion {
                gaze,
                lid: lerp(r.lids[0], r.lids[1], beat),
                bob: r.lift * beat,
                pitch: r.nod * beat,
                roll: r.roll * beat,
                squint: 0.,
            }
        } else {
            motion::sample(&self.tag, age, gaze)
        }
    }
}

/// Serialized expression definitions shared with the speech-expression mapping.
#[derive(Deserialize)]
struct Catalog {
    front: Contour,
    rear: Contour,
    moods: BTreeMap<String, Mood>,
    reactions: BTreeMap<String, Reaction>,
}

/// Load the embedded catalog and retain its stable expression ordering.
fn expressions() -> Vec<Expression> {
    let data: Catalog =
        serde_json::from_str(include_str!("../../../../contracts/expressions.json"))
            .expect("embedded eye expression catalog");
    let mut entries: Vec<_> = data
        .moods
        .iter()
        .map(|(tag, m)| (tag.clone(), m.clone(), None))
        .collect();
    for (tag, r) in data.reactions {
        let mut mood = data.moods[&r.base].clone();
        mood.entry = 340.;
        mood.first_blink = None;
        mood.blink_interval = None;
        mood.double_blink_chance = None;
        entries.push((tag, mood, Some(r)));
    }
    entries
        .into_iter()
        .map(|(tag, mood, reaction)| {
            let front = array::from_fn(|i| {
                if i % 2 == 0 {
                    data.front[i]
                } else {
                    mood.heights[i / 2]
                }
            });
            let (rear, shut) = if tag == "neutral" {
                let y = [
                    134., 131., 139., 139., 139., 127., 125., 123., 133.5, 138.5, 143.5, 144.,
                    140., 137., 136., 134.,
                ];
                (
                    data.rear,
                    array::from_fn(|i| if i % 2 == 0 { front[i] } else { y[i / 2] }),
                )
            } else {
                (
                    inset(front, mood.seam, mood.depth),
                    closed_contour(mood.seam),
                )
            };
            let rear_shut = inset(shut, mood.seam, 1.4);
            Expression {
                tag,
                mood,
                reaction,
                front,
                rear,
                shut,
                rear_shut,
            }
        })
        .collect()
}

/// Renderable eye state after expression, pose and gaze blending.
#[derive(Clone)]
pub(super) struct Scene {
    pub front: Contour,
    pub rear: Contour,
    pub motion: Motion,
    pub y: f32,
    pub breath: f32,
    pub depth: f32,
}

impl Scene {
    /// Interpolate the outgoing scene toward its successor during a transition.
    pub fn blend(&self, next: &Self, weight: f32) -> Self {
        Self {
            front: mix(&self.front, &next.front, weight),
            rear: mix(&self.rear, &next.rear, weight),
            motion: self.motion.blend(next.motion, weight),
            y: lerp(self.y, next.y, weight),
            depth: lerp(self.depth, next.depth, weight),
            breath: lerp(self.breath, next.breath, weight),
        }
    }
}

/// Track the current blink phase and its timing.
struct Blink {
    start: f64,
    close: f32,
    hold: f32,
    open: f32,
    double: bool,
}

/// Distinguish gaze movement from pauses between movements.
enum LookPhase {
    Out,
    Hold,
    Back,
}
/// Keep the origin, target and timing of the current gaze.
struct Look {
    phase: LookPhase,
    start: f64,
    duration: f32,
    x: f32,
    y: f32,
    blink: bool,
}

/// Collect interpolated geometry and motion for a frame.
#[derive(Clone, Copy)]
struct Pose {
    index: usize,
    start: f64,
}

/// Own expression selection and stateful timers across rendered frames.
pub(super) struct Animation {
    catalog: Vec<Expression>,
    neutral: usize,
    rng: fastrand::Rng,
    pose: Pose,
    previous: Option<Pose>,
    now: f64,
    blink: Option<Blink>,
    next_blink: f64,
    last_blink: f64,
    following: bool,
    look: Option<Look>,
    next_look: f64,
    direction: f32,
    x: f32,
    y: f32,
}

/// Advance the local random state used for natural blink and gaze timing.
fn random(rng: &mut fastrand::Rng, bounds: [f32; 2]) -> f32 {
    lerp(bounds[0], bounds[1], rng.f32())
}

impl Animation {
    /// Initialize the animation clock, catalog and starting expression.
    pub fn new(mut rng: fastrand::Rng) -> Self {
        let catalog = expressions();
        let index = catalog.iter().position(|e| e.tag == "neutral").unwrap();
        Self {
            catalog,
            neutral: index,
            pose: Pose { index, start: 0. },
            previous: None,
            now: 0.,
            blink: None,
            next_blink: random(&mut rng, [1800., 2700.]).into(),
            last_blink: f64::NEG_INFINITY,
            following: false,
            look: None,
            next_look: random(&mut rng, [4900., 6700.]).into(),
            direction: if rng.bool() { -1. } else { 1. },
            x: 0.,
            y: 0.,
            rng,
        }
    }

    /// Create or select the resting animation state used while the assistant is idle.
    pub fn asleep(&self) -> Scene {
        let neutral = &self.catalog[self.neutral];
        Scene {
            front: neutral.shut,
            rear: neutral.rear_shut,
            depth: 1.4 / 13.,
            motion: Motion::default(),
            y: 0.,
            breath: 0.,
        }
    }

    /// Return the transition duration for entering the selected expression.
    pub fn entry_seconds(&self) -> f32 {
        self.catalog[self.pose.index].mood.entry / 1000.
    }

    /// Apply a live expression cue while preserving smooth transitions.
    pub fn set_live_expression(&mut self, tag: &str) {
        let index = self
            .catalog
            .iter()
            .position(|e| e.tag == tag)
            .unwrap_or(self.neutral);
        self.select(index);
        // Interpolate the live display from the last frame actually shown.
        self.previous = None;
    }

    /// Move the preview selection by the requested relative step.
    pub fn change(&mut self) {
        let mut index = self.rng.usize(..self.catalog.len() - 1);
        if index >= self.pose.index {
            index += 1;
        }
        self.select(index);
    }

    /// Start transitioning to the expression at a specific catalog index.
    fn select(&mut self, index: usize) {
        // The preview changes after two seconds. The longest transition ends at 730 ms.
        self.previous = Some(self.pose);
        self.pose = Pose {
            index,
            start: self.now,
        };
        if let Some(bounds) = self.catalog[index].mood.first_blink
            && self.blink.is_none()
            && !self.following
        {
            self.next_blink = self
                .next_blink
                .min(self.now + f64::from(random(&mut self.rng, bounds)));
        }
    }

    /// Advance lid closure and schedule the next blink.
    fn update_blink(&mut self) -> f32 {
        let mood = &self.catalog[self.pose.index].mood;
        if self.blink.is_none() && self.now >= self.next_blink {
            let mut duration = |bounds| random(&mut self.rng, bounds) * mood.blink_time;
            self.blink = Some(Blink {
                start: self.now,
                close: duration([85., 105.]),
                hold: duration([24., 36.]),
                open: duration([165., 205.]),
                double: !self.following && self.rng.f32() < mood.double_blink_chance.unwrap_or(0.1),
            });
            self.following = false;
            self.last_blink = self.now;
        }
        let Some(b) = &self.blink else { return 0. };
        let t = (self.now - b.start) as f32;
        if t < b.close {
            return smooth(t / b.close);
        }
        let opening = t - b.close - b.hold;
        if opening < 0. {
            return 1.;
        }
        if opening < b.open {
            let p = opening / b.open;
            return (1. - p).powi(3) * (1. + 3. * p);
        }
        self.following = b.double;
        let gap = if self.following {
            [145., 200.]
        } else {
            mood.blink_interval.unwrap_or([3800., 6900.])
        };
        self.next_blink = self.now + f64::from(random(&mut self.rng, gap));
        self.blink = None;
        0.
    }

    /// Advance the gaze toward its target and schedule its next movement.
    fn update_look(&mut self) {
        let speed = self.catalog[self.pose.index].mood.look_time;
        let Some(look) = &mut self.look else {
            if self.now >= self.next_look && self.blink.is_none() && !self.following {
                if self.rng.f32() < 0.7 {
                    self.direction *= -1.;
                }
                self.look = Some(Look {
                    phase: LookPhase::Out,
                    start: self.now,
                    duration: random(&mut self.rng, [310., 440.]) * speed,
                    x: random(&mut self.rng, [4.5, 7.5]) * self.direction,
                    y: random(&mut self.rng, [-2., 1.8]),
                    blink: self.rng.f32() < 0.38,
                });
            }
            return;
        };
        let t = ((self.now - look.start) as f32 / look.duration).clamp(0., 1.);
        match look.phase {
            LookPhase::Out => {
                self.x = look.x * smooth(t);
                self.y = look.y * smooth(t);
                if t == 1. {
                    look.phase = LookPhase::Hold;
                    look.start = self.now;
                    look.duration = random(&mut self.rng, [1100., 1900.]) * speed;
                    if look.blink && self.now - self.last_blink > 1600. {
                        self.next_blink = self
                            .next_blink
                            .min(self.now + f64::from(look.duration * 0.56));
                    }
                }
            }
            LookPhase::Hold if t == 1. => {
                look.phase = LookPhase::Back;
                look.start = self.now;
                look.duration = random(&mut self.rng, [490., 670.]) * speed;
            }
            LookPhase::Back => {
                self.x = look.x * (1. - smooth(t));
                self.y = look.y * (1. - smooth(t));
                if t == 1. {
                    self.look = None;
                    self.next_look = self.now + f64::from(random(&mut self.rng, [5600., 10300.]));
                }
            }
            LookPhase::Hold => {}
        }
    }

    /// Sample the current scene after advancing expression, blink and gaze timing.
    pub fn advance(&mut self, dt_ms: f64) -> Scene {
        self.now += dt_ms.min(50.);
        self.update_look();
        let blink = self.update_blink();
        let target = &self.catalog[self.pose.index];
        let age = (self.now - self.pose.start) as f32;
        let weight = smooth(age / target.mood.entry);
        if weight >= 1. {
            self.previous = None;
        }
        let mut m = target.motion(age, self.x);
        if let Some(p) = self.previous {
            m = self.catalog[p.index]
                .motion((self.now - p.start) as f32, self.x)
                .blend(m, weight);
        }
        let closed = lerp(m.lid, 1., blink);
        let contours = |e: &Expression| {
            (
                mix(&e.front, &e.shut, closed),
                mix(&e.rear, &e.rear_shut, closed),
            )
        };
        let (mut front, mut rear) = contours(target);
        let mut depth = target.mood.depth;
        if let Some(p) = self.previous {
            let previous = &self.catalog[p.index];
            let (a, b) = contours(previous);
            front = mix(&a, &front, weight);
            rear = mix(&b, &rear, weight);
            depth = lerp(previous.mood.depth, depth, weight);
        }
        Scene {
            front,
            rear,
            motion: m,
            y: self.y,
            depth: lerp(depth, 1.4, closed) / 13.,
            breath: -((self.now % 7400.) as f32 * TAU / 7400.).sin() * 0.95,
        }
    }
}

#[cfg(test)]
mod tests;
