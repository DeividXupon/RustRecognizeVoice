//! Sample bounded expression motion and interpolate it across transitions.

// Movement uses SVG units and milliseconds as in xupon-idle.html.
use super::lerp;
use std::f32::consts::PI;

/// Ease a normalized progress value into a continuous transition.
pub(super) fn smooth(t: f32) -> f32 {
    let t = t.clamp(0., 1.);
    t * t * t * (t * (t * 6. - 15.) + 10.)
}

/// Sample the periodic component of an expression motion.
fn wave(t: f32, period: f32, power: i32) -> f32 {
    (PI * t / period).sin().powi(power)
}

/// Sample a transient accent within the requested timing window.
fn pulse(t: f32, cycle: f32, start: f32, duration: f32) -> f32 {
    wave((t % cycle - start).clamp(0., duration), duration, 2)
}

/// Independent movement components applied to eye geometry and position.
#[derive(Default, Clone, Copy)]
pub(super) struct Motion {
    pub bob: f32,
    pub gaze: f32,
    pub pitch: f32,
    pub roll: f32,
    pub squint: f32,
    pub lid: f32,
}

impl Motion {
    /// Interpolate each motion component across the expression transition.
    pub fn blend(self, b: Self, w: f32) -> Self {
        Self {
            bob: lerp(self.bob, b.bob, w),
            gaze: lerp(self.gaze, b.gaze, w),
            pitch: lerp(self.pitch, b.pitch, w),
            roll: lerp(self.roll, b.roll, w),
            squint: lerp(self.squint, b.squint, w),
            lid: lerp(self.lid, b.lid, w),
        }
    }
}

/// Evaluate named expression motion at the supplied age and gaze.
pub(super) fn sample(tag: &str, t: f32, idle_gaze: f32) -> Motion {
    let mut m = Motion {
        gaze: idle_gaze,
        ..Motion::default()
    };
    match tag {
        "happy" => m.bob = -2.8 * wave(t, 1550., 2),
        "sad" => m.bob = 4.5 * wave(t, 4300., 2),
        "angry" => m.bob = 2. * wave(t, 2600., 8),
        "excited" => m.bob = -7. * pulse(t, 1900., 0., 370.) - 4. * pulse(t, 1900., 370., 330.),
        "surprised" => m.bob = -7. * (-t / 530.).exp() * wave(t, 650., 1),
        "scared" => {
            m.bob = -8. * (-t / 480.).exp() * wave(t, 520., 1)
                + 0.56 * wave(2. * t, 230., 1)
                + 0.19 * wave(2. * t, 327., 1)
                - 0.8 * wave(t, 1650., 2)
        }
        "nervous" => m.bob = 1.7 * wave(4. * (t % 2100.), 560., 1) * pulse(t, 2100., 0., 560.),
        "worried" => {
            let phase = (t + 210.) % 1640.;
            let direction = if phase < 820. { 1. } else { -1. };
            m.gaze = direction * 8. * (2. * smooth((phase % 820.) / 420.) - 1.);
            m.bob = 2.8 * wave(t, 3000., 4);
        }
        "calm" => m.bob = -1.6 * wave(t, 4600., 2),
        "confused" => {
            m.roll = -5. - 2.5 * wave(t, 2300., 2);
            m.squint = 0.33;
        }
        "frustrated" => m.bob = 7. * wave(t, 2800., 4),
        "annoyed" => {
            let beat = t % 1800.;
            m.squint = 0.14
                + if beat < 360. {
                    0.30 * wave(2. * beat, 360., 2)
                } else {
                    0.
                };
        }
        "disgusted" => {
            m.squint = 0.36;
            m.roll = 3.5;
            m.bob = -4. * wave(t, 2600., 4);
        }
        "disappointed" => m.bob = 6. * smooth(t / 1100.),
        "curious" => {
            m.roll = 3. + 2. * wave(t, 2400., 2);
            m.squint = 0.12;
        }
        "embarrassed" => {
            m.gaze = 5. + 3. * wave(t, 2600., 2);
            m.bob = m.gaze;
        }
        "proud" => m.pitch = -5. - 2. * wave(t, 3200., 2),
        "relieved" => m.bob = 4.8 * wave(t.min(1800.), 1800., 2),
        "hopeful" => {
            m.bob = -3. * wave(t, 3000., 2);
            m.pitch = -3.;
        }
        "grateful" => m.pitch = 7. * wave(t.min(1450.), 1450., 2),
        "jealous" => {
            m.squint = 0.25;
            m.gaze = -5. - 2.5 * wave(t, 2300., 2);
        }
        "nostalgic" => {
            m.gaze = 4. * wave(t, 5400., 2);
            m.roll = -2.;
        }
        "regretful" => {
            m.pitch = 4. + 3. * wave(t, 3800., 2);
            m.gaze = -3.;
        }
        "tired" => m.bob = 4. * wave(t, 3400., 6),
        "bored" => {
            m.roll = 2.5;
            m.gaze = 5. * wave(2. * t, 7400., 1);
        }
        "sorrowful" => {
            m.bob = 4. + 2.4 * wave(t, 3300., 2);
            m.pitch = 4.;
        }
        "appalled" => {
            m.pitch = -5. * smooth(t / 620.);
            m.gaze = 0.;
        }
        "upset" => {
            m.bob = 2.5 * wave(t, 2100., 4);
            m.squint = 0.1;
        }
        "sarcastic" => {
            m.squint = 0.34;
            m.roll = -3.;
            m.gaze = 6. * smooth(t / 920.);
        }
        "ironic" => {
            m.pitch = -5. * pulse(t, 3200., 120., 900.);
            m.squint = 0.23 * pulse(t, 3200., 700., 850.);
        }
        "playfully" => {
            m.roll = 3.8 * wave(2. * t, 1900., 1);
            m.bob = -3.5 * pulse(t, 1900., 270., 540.);
        }
        "mischievously" => {
            m.squint = 0.16;
            m.gaze = -3. + 9. * pulse(t, 2700., 170., 840.);
        }
        "serious" => {
            m.gaze = 0.;
            m.pitch = 2.;
        }
        "confident" => {
            m.pitch = -3.5;
            m.gaze = 3. * smooth(t / 700.);
            m.roll = -1.3;
        }
        "thoughtful" => {
            m.squint = 0.15;
            m.gaze = -6. * smooth(t / 1200.);
            m.pitch = -3.5 * smooth(t / 1000.);
        }
        "hesitant" => m.pitch = 4. * pulse(t, 3000., 60., 740.) - 2. * pulse(t, 3000., 950., 680.),
        "friendly" => m.pitch = 3. * pulse(t, 4300., 200., 920.),
        "affectionate" => m.roll = 3. + 1.4 * wave(t, 3600., 2),
        "empathetic" => {
            m.roll = -2.;
            m.pitch = 5. * pulse(t, 4100., 250., 1280.);
        }
        "cheerfully" => {
            m.bob = -4. * wave(t, 1100., 2);
            m.roll = 2. * wave(2. * t, 2200., 1);
        }
        "dismissive" => {
            m.gaze = -8. * smooth(t / 560.);
            m.pitch = -4. * smooth(t / 420.);
        }
        "cheeky" => {
            m.roll = -2.5;
            m.squint = 0.14 + 0.75 * pulse(t, 3500., 480., 330.);
        }
        "deadpan" => m.gaze = 0.,
        "authoritative" => {
            m.gaze = 0.;
            m.pitch = 3. + 4. * pulse(t, 3500., 420., 640.);
        }
        "dramatic" => {
            m.roll = -6. * pulse(t, 3600., 50., 2100.);
            m.pitch = -7. * pulse(t, 3600., 200., 1600.);
        }
        "mysterious" => {
            m.squint = 0.19;
            m.gaze = 5. * wave(2. * t, 6600., 1);
        }
        "motivational" => {
            m.pitch = -2. + 8. * pulse(t, 2450., 180., 650.) + 4. * pulse(t, 2450., 980., 490.)
        }
        "robotic" => {
            let b = t % 3000.;
            m.gaze = 6. * smooth(b / 160.) - 12. * smooth((b - 1000.) / 220.)
                + 6. * smooth((b - 2000.) / 160.);
        }
        "nodding" => {
            m.gaze = 0.;
            m.pitch = 11. * pulse(t, 2450., 0., 540.) + 7. * pulse(t, 2450., 540., 480.);
        }
        "shaking" => {
            let phase = ((t % 2420.) / 1280.).min(1.);
            m.gaze = 13. * wave(4. * phase, 1., 1) * wave(phase, 1., 2);
        }
        _ => {}
    }
    m
}
