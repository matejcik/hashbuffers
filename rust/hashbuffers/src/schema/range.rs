//! Count ranges: how many elements or bytes a value may contain.
//!
//! The schema language spells a list range as `<..>`, `<N>`, or `<..N>`. All
//! three are an inclusive `min..=max` pair, with `u32::MAX` standing in for an
//! unbounded maximum. Fixed and maximum ranges therefore share one check.

/// The unbounded upper limit of a `<..>` range: `u32::MAX`.
///
/// Const generic arguments cannot be qualified paths, so string families spell
/// their maximum as this constant rather than `u32::MAX`.
pub const UNBOUNDED: u32 = u32::MAX;

/// An inclusive count range, `min..=max`.
///
/// Construct one with [`Range::new`], [`Range::fixed`], [`Range::max`], or
/// [`Range::UNBOUNDED`]. Codegen emits these as constants.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Range {
    min: u32,
    max: u32,
}

impl Range {
    /// `<..>`: any count.
    pub const UNBOUNDED: Self = Self::new(0, u32::MAX);

    /// A range with an explicit inclusive minimum and maximum.
    ///
    /// # Panics
    ///
    /// Panics when `min > max`. Codegen only emits ranges from checked schemas.
    pub const fn new(min: u32, max: u32) -> Self {
        assert!(min <= max, "range minimum above maximum");
        Self { min, max }
    }

    /// `<N>`: exactly `n` elements.
    pub const fn fixed(n: u32) -> Self {
        Self::new(n, n)
    }

    /// `<..N>`: at most `n` elements.
    pub const fn max(n: u32) -> Self {
        Self::new(0, n)
    }

    /// Returns the inclusive minimum.
    pub const fn min_count(self) -> u32 {
        self.min
    }

    /// Returns the inclusive maximum.
    pub const fn max_count(self) -> u32 {
        self.max
    }

    /// Returns true when `count` is inside the range.
    pub const fn contains(self, count: u32) -> bool {
        count >= self.min && count <= self.max
    }

    /// Returns true when the maximum is unbounded.
    pub const fn is_unbounded(self) -> bool {
        self.max == u32::MAX
    }
}

#[cfg(test)]
mod tests {
    use super::Range;

    #[test]
    fn constructors_and_containment() {
        let unbounded = Range::UNBOUNDED;
        assert!(unbounded.contains(0));
        assert!(unbounded.contains(u32::MAX));
        assert!(unbounded.is_unbounded());
        assert_eq!(
            (unbounded.min_count(), unbounded.max_count()),
            (0, u32::MAX)
        );

        let fixed = Range::fixed(3);
        assert!(!fixed.contains(2));
        assert!(fixed.contains(3));
        assert!(!fixed.contains(4));
        assert!(!fixed.is_unbounded());

        let max = Range::max(4);
        assert!(max.contains(0));
        assert!(max.contains(4));
        assert!(!max.contains(5));
        assert_eq!(max.min_count(), 0);

        let explicit = Range::new(2, 4);
        assert!(!explicit.contains(1));
        assert!(explicit.contains(2));
        assert!(explicit.contains(4));
        assert!(!explicit.contains(5));
    }

    #[test]
    #[should_panic(expected = "range minimum above maximum")]
    fn inverted_range_panics() {
        let _ = Range::new(5, 4);
    }
}
