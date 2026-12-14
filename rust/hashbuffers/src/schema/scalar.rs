//! Scalar values: integers, `bool`, enums, and open enums.
//!
//! A scalar that is a struct member is a *compact integer*: a `DATA` array of
//! at most `WIDTH` bytes in little-endian order, shortest form, with the value
//! sign-extended from bit 7 of the last byte. A scalar that is a list element
//! is a fixed-width `DATA` array.
//!
//! [`Scalar`] is implemented for the primitive integers and `bool` here, and by
//! codegen for each enum. [`Open`] wraps an enum type to accept unknown
//! discriminants, as an `open` enum in the schema requires.

use super::error::Error;
use super::range::Range;
use super::resolve::SchemaType;
use crate::codec::{Array, Data, EntryType};

/// A value encoded as an integer of a fixed width.
///
/// Implemented for `u8`–`u64`, `i8`–`i64`, `bool`, every generated enum, and
/// [`Open`]. Decoding rejects values that the type cannot represent, including
/// unknown discriminants of sealed enums and `bool`s other than 0 and 1.
pub trait Scalar: Copy {
    /// Encoded width in bytes.
    const WIDTH: usize;

    /// The error reason reported when a value is rejected.
    const INVALID: &'static str;

    /// Decodes a compact integer: at most [`WIDTH`](Self::WIDTH) bytes,
    /// little-endian, sign-extended from bit 7 of the last byte.
    ///
    /// Returns `None` when `bytes` is too long or the value is not a member of
    /// this type.
    fn from_compact(bytes: &[u8]) -> Option<Self>;

    /// Decodes a fixed-width element: exactly [`WIDTH`](Self::WIDTH) bytes,
    /// little-endian.
    fn from_fixed(bytes: &[u8]) -> Option<Self>;

    /// Returns the value's raw bits, zero-extended to 64 bits.
    ///
    /// For signed types this is the two's-complement pattern of the declared
    /// width, not a sign-extended one; callers truncate to
    /// [`WIDTH`](Self::WIDTH).
    fn to_u64(self) -> u64;
}

/// Decodes at most `width` bytes.
///
/// Zero bytes decode as `0`. Returns `None` when `bytes` is wider than `width`.
///
/// The spec says a *signed* reader pre-fills the value with the sign bit (bit 7
/// of the last byte) before copying the bytes in; an unsigned reader
/// zero-fills. So `u16` decodes `[0xff]` as 255, while `i16` decodes it as -1.
pub(crate) fn compact_value(bytes: &[u8], width: usize, signed: bool) -> Option<u64> {
    if bytes.len() > width {
        return None;
    }
    let mut value = 0u64;
    for (offset, byte) in bytes.iter().enumerate() {
        value |= u64::from(*byte) << (8 * offset);
    }
    if signed {
        if let Some(last) = bytes.last() {
            if last & 0x80 != 0 {
                let filled = 8 * bytes.len();
                if filled < 64 {
                    value |= u64::MAX << filled;
                }
            }
        }
    }
    Some(value)
}

/// Decodes at most `width` bytes, little-endian, without sign extension.
pub(crate) fn unsigned_value(bytes: &[u8], width: usize) -> Option<u64> {
    if bytes.len() > width {
        return None;
    }
    fixed_value_short(bytes)
}

/// Decodes exactly `width` bytes, little-endian, without sign extension.
pub(crate) fn fixed_value(bytes: &[u8], width: usize) -> Option<u64> {
    if bytes.len() != width {
        return None;
    }
    fixed_value_short(bytes)
}

/// Decodes any number of bytes, little-endian, without sign extension.
fn fixed_value_short(bytes: &[u8]) -> Option<u64> {
    let mut value = 0u64;
    for (offset, byte) in bytes.iter().enumerate() {
        value |= u64::from(*byte) << (8 * offset);
    }
    Some(value)
}

macro_rules! impl_scalar_integer {
    ($($ty:ty => $signed:expr),* $(,)?) => {
        $(
            impl Scalar for $ty {
                const WIDTH: usize = core::mem::size_of::<$ty>();
                const INVALID: &'static str = "invalid integer value";

                fn from_compact(bytes: &[u8]) -> Option<Self> {
                    compact_value(bytes, Self::WIDTH, $signed).map(|value| value as Self)
                }

                fn from_fixed(bytes: &[u8]) -> Option<Self> {
                    fixed_value(bytes, Self::WIDTH).map(|value| value as Self)
                }

                fn to_u64(self) -> u64 {
                    let bits = (Self::WIDTH * 8) as u32;
                    if bits == 64 {
                        self as u64
                    } else {
                        (self as u64) & ((1u64 << bits) - 1)
                    }
                }
            }
        )*
    };
}

impl_scalar_integer!(
    u8 => false,
    u16 => false,
    u32 => false,
    u64 => false,
    i8 => true,
    i16 => true,
    i32 => true,
    i64 => true,
);

impl Scalar for bool {
    const WIDTH: usize = 1;
    const INVALID: &'static str = "invalid bool value";

    fn from_compact(bytes: &[u8]) -> Option<Self> {
        match compact_value(bytes, Self::WIDTH, false)? as u8 {
            0 => Some(false),
            1 => Some(true),
            _ => None,
        }
    }

    fn from_fixed(bytes: &[u8]) -> Option<Self> {
        match fixed_value(bytes, Self::WIDTH)? as u8 {
            0 => Some(false),
            1 => Some(true),
            _ => None,
        }
    }

    fn to_u64(self) -> u64 {
        u64::from(self as u8)
    }
}

/// An enum that accepts discriminants the schema does not list.
///
/// An `open` enum in the schema decodes to `Open<E>`: known discriminants
/// become [`Known`](Self::Known), everything else is preserved bit-for-bit in
/// [`Unknown`](Self::Unknown) so it can be re-encoded or logged.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Open<E> {
    /// A discriminant declared by the schema.
    Known(E),
    /// Any other discriminant, zero-extended to 64 bits.
    ///
    /// Its width is the enum's `repr`, so it is always below
    /// `2^(8 * E::WIDTH)`.
    Unknown(u64),
}

impl<E: Scalar> Open<E> {
    /// Returns the known member, or `None` for an unknown discriminant.
    pub const fn known(self) -> Option<E> {
        match self {
            Self::Known(value) => Some(value),
            Self::Unknown(_) => None,
        }
    }

    /// Returns the raw discriminant.
    pub fn to_raw(self) -> u64 {
        match self {
            Self::Known(value) => value.to_u64(),
            Self::Unknown(raw) => raw,
        }
    }
}

impl<E: Scalar> Scalar for Open<E> {
    const WIDTH: usize = E::WIDTH;
    const INVALID: &'static str = "invalid enum value";

    fn from_compact(bytes: &[u8]) -> Option<Self> {
        // Enums are unsigned, so the raw bits are zero-extended, not sign-filled.
        let raw = unsigned_value(bytes, Self::WIDTH)?;
        Some(match E::from_compact(bytes) {
            Some(known) => Self::Known(known),
            None => Self::Unknown(raw),
        })
    }

    fn from_fixed(bytes: &[u8]) -> Option<Self> {
        let raw = fixed_value(bytes, Self::WIDTH)?;
        Some(match E::from_fixed(bytes) {
            Some(known) => Self::Known(known),
            None => Self::Unknown(raw),
        })
    }

    fn to_u64(self) -> u64 {
        self.to_raw()
    }
}

/// The schema family of a single scalar member.
///
/// `T` is the decoded type: a primitive, `bool`, a generated enum, or
/// [`Open`] of a generated enum.
pub struct ScalarOf<T: Scalar>(core::marker::PhantomData<T>);

impl<T: Scalar> SchemaType for ScalarOf<T> {
    type View<'a> = T;

    const LEAF: EntryType = EntryType::DATA;
    const RANGE: Range = Range::UNBOUNDED;

    fn open<'a>(array: Array<'a>) -> Result<Self::View<'a>, Error> {
        let data = data_of(array)?;
        check_unit_stride(data)?;
        let bytes = data.bytes();
        if bytes.len() > T::WIDTH {
            return Err(Error::IntegerTooWide { index: 0 });
        }
        T::from_compact(bytes.as_slice()).ok_or(Error::InvalidValue {
            index: 0,
            reason: T::INVALID,
        })
    }
}

/// The schema family of a list of fixed-width scalars.
///
/// `MIN..=MAX` is the allowed element count. Elements are `T::WIDTH` bytes wide
/// in both the wire stride and the encoding.
pub struct ScalarListOf<T: Scalar, const MIN: u32, const MAX: u32>(core::marker::PhantomData<T>);

impl<T: Scalar, const MIN: u32, const MAX: u32> SchemaType for ScalarListOf<T, MIN, MAX> {
    type View<'a> = super::list::ScalarList<'a, T>;

    const LEAF: EntryType = EntryType::DATA;
    const RANGE: Range = Range::new(MIN, MAX);

    fn open<'a>(array: Array<'a>) -> Result<Self::View<'a>, Error> {
        let data = data_of(array)?;
        // An embedded DATA span has no stride on the wire; the element width is
        // the schema's. A DATA block stores it, and it must match.
        if let Some(stride) = data.stride() {
            if usize::from(stride) != T::WIDTH {
                return Err(Error::BadStride { index: 0 });
            }
        }
        let data =
            Data::new(data.bytes(), T::WIDTH as u16).map_err(|_| Error::BadStride { index: 0 })?;
        let count = data.len() as u32;
        if !Self::RANGE.contains(count) {
            return Err(Error::CountOutOfRange { index: 0 });
        }
        for element in data.bytes().as_slice().chunks_exact(T::WIDTH) {
            if T::from_fixed(element).is_none() {
                return Err(Error::InvalidValue {
                    index: 0,
                    reason: T::INVALID,
                });
            }
        }
        Ok(super::list::ScalarList::new(data))
    }
}

/// Returns the `DATA` view of `array`, or a wrong-type error.
pub(crate) fn data_of<'a>(array: Array<'a>) -> Result<Data<'a>, Error> {
    array.as_data().ok_or(Error::WrongArrayType { index: 0 })
}

/// Rejects a `DATA` block whose stride is not 1, as used by scalars and
/// strings.
pub(crate) fn check_unit_stride(data: Data<'_>) -> Result<(), Error> {
    match data.stride() {
        Some(1) | None => Ok(()),
        Some(_) => Err(Error::BadStride { index: 0 }),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::codec::{Array, EntryType, Links, SizeMaxSlice, Table};
    use crate::schema::fixtures::{block_data, embedded_data};
    use crate::schema::range::UNBOUNDED;

    #[test]
    fn compact_integers_round_trip_every_width_and_sign() {
        // Zero is the empty array.
        assert_eq!(u8::from_compact(&[]), Some(0));
        assert_eq!(i64::from_compact(&[]), Some(0));
        assert_eq!(bool::from_compact(&[]), Some(false));

        for value in [0u8, 1, 2, 127, 128, 200, 255] {
            let bytes = value.to_le_bytes();
            let shortest = &bytes[..bytes.iter().rposition(|b| *b != 0).map_or(0, |i| i + 1)];
            assert_eq!(u8::from_compact(shortest), Some(value), "u8 {value}");
            assert_eq!(u8::from_fixed(&bytes), Some(value), "u8 fixed {value}");
        }

        assert_eq!(u16::from_compact(&[0x34, 0x12]), Some(0x1234));
        assert_eq!(
            u32::from_compact(&[0x78, 0x56, 0x34, 0x12]),
            Some(0x1234_5678)
        );
        assert_eq!(
            u64::from_compact(&[0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff]),
            Some(u64::MAX)
        );
        assert_eq!(
            i64::from_compact(&[0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x80]),
            Some(i64::MIN)
        );

        // Signed values are sign-extended from bit 7 of the last byte.
        assert_eq!(i8::from_compact(&[0xff]), Some(-1));
        assert_eq!(i8::from_compact(&[0x80]), Some(-128));
        assert_eq!(i8::from_compact(&[0x7f]), Some(127));
        assert_eq!(i16::from_compact(&[0xff]), Some(-1));
        assert_eq!(i16::from_compact(&[0x00, 0x80]), Some(-32768));
        assert_eq!(i32::from_compact(&[0xff, 0xff, 0xff]), Some(-1));
        assert_eq!(i64::from_compact(&[0xff, 0xff, 0xff, 0xff]), Some(-1));

        // Unsigned types ignore the sign extension once truncated.
        assert_eq!(u16::from_compact(&[0x00, 0x80]), Some(0x8000));
        // Unsigned types zero-fill, as the spec and the Python reader do.
        assert_eq!(u32::from_compact(&[0xff]), Some(255));
        assert_eq!(u16::from_compact(&[0xff]), Some(255));
        assert_eq!(u16::from_compact(&[0xff, 0x00]), Some(255));
        assert_eq!(u32::from_compact(&[0x80]), Some(128));
        // Signed types sign-fill, so the same byte is a different value.
        assert_eq!(i16::from_compact(&[0xff]), Some(-1));
        assert_eq!(i16::from_compact(&[0xff, 0x00]), Some(255));
    }

    #[test]
    fn compact_integers_reject_too_wide_values() {
        assert_eq!(u8::from_compact(&[0, 0]), None);
        assert_eq!(i8::from_compact(&[0, 0]), None);
        assert_eq!(u16::from_compact(&[0, 0, 0]), None);
        assert_eq!(u64::from_compact(&[0; 9]), None);
        assert_eq!(bool::from_compact(&[0, 0]), None);
        assert_eq!(u32::from_fixed(&[0, 0, 0]), None);
        assert_eq!(u32::from_fixed(&[0, 0, 0, 0, 0]), None);
    }

    #[test]
    fn bools_accept_only_zero_and_one() {
        assert_eq!(bool::from_compact(&[0]), Some(false));
        assert_eq!(bool::from_compact(&[1]), Some(true));
        assert_eq!(bool::from_compact(&[2]), None);
        assert_eq!(bool::from_compact(&[0x80]), None);
        assert_eq!(bool::from_compact(&[0xff]), None);
        assert_eq!(bool::from_fixed(&[2]), None);
        assert_eq!(bool::from_fixed(&[0xff]), None);
    }

    #[test]
    fn open_enums_keep_unknown_discriminants() {
        // `Sealed` stands in for a generated enum with members 0 and 1.
        #[derive(Clone, Copy, Debug, PartialEq, Eq)]
        struct Sealed(u8);

        impl Scalar for Sealed {
            const WIDTH: usize = 1;
            const INVALID: &'static str = "unknown enum value";

            fn from_compact(bytes: &[u8]) -> Option<Self> {
                match compact_value(bytes, 1, false)? as u8 {
                    0 | 1 => Some(Self(compact_value(bytes, 1, false)? as u8)),
                    _ => None,
                }
            }

            fn from_fixed(bytes: &[u8]) -> Option<Self> {
                match fixed_value(bytes, 1)? as u8 {
                    0 | 1 => Some(Self(fixed_value(bytes, 1)? as u8)),
                    _ => None,
                }
            }

            fn to_u64(self) -> u64 {
                u64::from(self.0)
            }
        }

        assert_eq!(
            Open::<Sealed>::from_compact(&[1]),
            Some(Open::Known(Sealed(1)))
        );
        assert_eq!(Open::<Sealed>::from_compact(&[7]), Some(Open::Unknown(7)));
        assert_eq!(
            Open::<Sealed>::from_compact(&[0xff]),
            Some(Open::Unknown(0xff))
        );
        assert_eq!(Open::<Sealed>::from_compact(&[0, 0]), None);
        assert_eq!(Open::<Sealed>::from_fixed(&[7]), Some(Open::Unknown(7)));
        assert_eq!(
            Open::<Sealed>::from_fixed(&[1]),
            Some(Open::Known(Sealed(1)))
        );
        assert_eq!(Open::Known(Sealed(1)).known(), Some(Sealed(1)));
        assert_eq!(Open::<Sealed>::Unknown(9).known(), None);
        assert_eq!(Open::Known(Sealed(1)).to_raw(), 1);
        assert_eq!(Open::<Sealed>::Unknown(9).to_raw(), 9);
        assert_eq!(Open::<Sealed>::WIDTH, 1);
    }

    #[test]
    fn scalar_members_validate_type_width_and_stride() {
        let array = embedded_data(&[0x2a]);
        assert_eq!(ScalarOf::<u8>::open(array), Ok(42));
        assert_eq!(
            ScalarOf::<u8>::open(embedded_data(&[])),
            Ok(0),
            "zero is the empty array"
        );
        assert_eq!(
            ScalarOf::<u8>::open(embedded_data(&[0x2a, 0x00])),
            Err(Error::IntegerTooWide { index: 0 })
        );
        assert_eq!(ScalarOf::<i16>::open(embedded_data(&[0xff])), Ok(-1));
        assert_eq!(
            ScalarOf::<u8>::open(block_data(&[0x2a, 0x00], 2)),
            Err(Error::BadStride { index: 0 })
        );
        assert_eq!(ScalarOf::<u8>::open(block_data(&[0x2a], 1)), Ok(42));
        assert_eq!(
            ScalarOf::<bool>::open(embedded_data(&[2])),
            Err(Error::InvalidValue {
                index: 0,
                reason: "invalid bool value"
            })
        );
    }

    #[test]
    fn scalar_members_reject_wrong_array_types() {
        let mut payload = [0u8; 36];
        payload[32..].copy_from_slice(&1u32.to_le_bytes());
        let links = Links::parse_embedded(SizeMaxSlice::new(&payload).expect("fits")).unwrap();
        assert_eq!(
            ScalarOf::<u8>::open(Array::Links(links)),
            Err(Error::WrongArrayType { index: 0 })
        );
        assert_eq!(
            ScalarOf::<u8>::open(Array::Table(Table::empty())),
            Err(Error::WrongArrayType { index: 0 })
        );
    }

    #[test]
    fn scalar_lists_check_stride_count_and_values() {
        assert_eq!(
            ScalarListOf::<u8, 0, 4>::open(embedded_data(&[1, 2, 3])).map(|list| list.len()),
            Ok(3)
        );
        assert_eq!(
            ScalarListOf::<u8, 0, 2>::open(embedded_data(&[1, 2, 3])).err(),
            Some(Error::CountOutOfRange { index: 0 })
        );
        assert_eq!(
            ScalarListOf::<u8, 4, 4>::open(embedded_data(&[1, 2, 3])).err(),
            Some(Error::CountOutOfRange { index: 0 })
        );
        assert_eq!(
            ScalarListOf::<u16, 0, UNBOUNDED>::open(embedded_data(&[1, 2, 3])).err(),
            Some(Error::BadStride { index: 0 }),
            "byte length must be a whole number of elements"
        );
        assert_eq!(
            ScalarListOf::<u16, 0, UNBOUNDED>::open(block_data(&[1, 2, 3, 4], 4)).err(),
            Some(Error::BadStride { index: 0 }),
            "a block's stored stride must match the element width"
        );
        assert_eq!(
            ScalarListOf::<u16, 0, UNBOUNDED>::open(block_data(&[1, 2, 3, 4], 2))
                .map(|list| list.len()),
            Ok(2)
        );
        assert_eq!(
            ScalarListOf::<bool, 0, UNBOUNDED>::open(embedded_data(&[0, 1, 2])).err(),
            Some(Error::InvalidValue {
                index: 0,
                reason: "invalid bool value"
            })
        );
        assert_eq!(
            ScalarListOf::<u8, 0, UNBOUNDED>::open(Array::Table(Table::empty())).err(),
            Some(Error::WrongArrayType { index: 0 })
        );
    }

    #[test]
    fn unit_stride_helper() {
        let embedded = match embedded_data(&[1]) {
            Array::Data(data) => data,
            _ => unreachable!(),
        };
        assert_eq!(check_unit_stride(embedded), Ok(()));
        let unit = match block_data(&[1], 1) {
            Array::Data(data) => data,
            _ => unreachable!(),
        };
        assert_eq!(check_unit_stride(unit), Ok(()));
        let wide = match block_data(&[1, 2], 2) {
            Array::Data(data) => data,
            _ => unreachable!(),
        };
        assert_eq!(check_unit_stride(wide), Err(Error::BadStride { index: 0 }));
    }

    #[test]
    fn scalar_entry_type_is_data() {
        assert_eq!(<ScalarOf<u8> as SchemaType>::LEAF, EntryType::DATA);
        assert_eq!(
            <ScalarListOf<u8, 0, 1> as SchemaType>::LEAF,
            EntryType::DATA
        );
        assert_eq!(<ScalarOf<u8> as SchemaType>::RANGE, Range::UNBOUNDED);
        assert_eq!(<ScalarListOf<u8, 0, 1> as SchemaType>::RANGE, Range::max(1));
    }
}
