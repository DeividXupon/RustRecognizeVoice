//! Blend eyelid contours while preserving the seam of a fully closed eye.

use super::{Contour, lerp};

/// Sample the lid seam height for the supplied position.
fn seam_height([outer, middle, inner]: [f32; 3], t: f32) -> f32 {
    lerp(outer, inner, t) + 4. * t * (1. - t) * (middle - (outer + inner) / 2.)
}

/// Move control points inward to form the recessed inner eye shape.
pub(super) fn inset(mut front: Contour, seam: [f32; 3], distance: f32) -> Contour {
    for p in front.as_chunks_mut::<2>().0 {
        let axis = seam_height(seam, (p[0] - 116.) / 135.);
        p[0] += distance;
        p[1] = seam_height(seam, (p[0] - 116.) / 135.) + 0.86 * (p[1] - axis);
    }
    front
}

/// Collapse the eye outline onto its closed-lid seam.
pub(super) fn closed_contour(seam: [f32; 3]) -> Contour {
    let mut points = [0.; 32];
    points[..2].copy_from_slice(&[116., seam[0]]);
    let knots = [0., 0.5, 1., 2. / 3., 1. / 3., 0.];
    for (segment, k) in points[2..]
        .as_chunks_mut::<6>()
        .0
        .iter_mut()
        .zip(knots.windows(2))
    {
        let (a, b) = (k[0], k[1]);
        let half_width = if b > a { -1.5 } else { 1.5 };
        let x = |t| 116. + 135. * t;
        let y = |t| seam_height(seam, t) + 4. * t * (1. - t) * half_width;
        let control = 2. * y((a + b) / 2.) - (y(a) + y(b)) / 2.;
        segment.copy_from_slice(&[
            x(lerp(a, b, 1. / 3.)),
            lerp(y(a), control, 2. / 3.),
            x(lerp(a, b, 2. / 3.)),
            lerp(y(b), control, 2. / 3.),
            x(b),
            y(b),
        ]);
    }
    points
}
