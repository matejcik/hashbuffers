Hashbuffers: an efficient, content-addressed wire format
========================================================

## Overview and motivation

The purpose of Hashbuffers is to enable resource-constrained devices, such as
hardware cryptographic signers, to reliably and efficiently access data
structures much larger than their memory.

The format splits the data structure into blocks with a maximum size of 8 KiB,
replacing large sub-structures with hash-based links to other blocks. A host
device (usually in a writer role) serves as a block repository, which the
constrained device (typically in a reader role) can query by hash.

The maximum total size of the data structure is effectively unlimited. The
maximum size of any single array is 2^32 elements; in particular, the maximum
size of a single byte array is 4 GiB.

Understanding the encoded data structure requires schema separate from the data.
A schema-less reader can only check structural validity of the encoding, and can
reliably follow all links to fetch the entire structure.

The format is designed to not require a deserialization step.

## Goals

The format is designed for **efficient processing on constrained devices**:
* Data can be accessed in place without the need for a deserialization step.
* After an up-front validation, it is safe to directly access fields and trust
  index values, without risk of OOB access.
* Certain choices are towards implementation simplicity and code size, at the
  expense of raw performance.

A malicious writer or block repository should not be able to cause security
issues for the reader.

By providing the root of a data structure, the writer commits to its entire
content. This specifically prevents a certain class of TOCTOU attacks, where a
malicious block repository would present one version of data in an initial phase
of reader's processing, and a different version in a later phase.

### Non-goals

The format itself does not provide confidentiality. In particular, a block
repository **can record access patterns**, which in some scenarios could leak
cryptographically sensitive information.

As stated in the [Goals](#goals) section, the spec makes certain choices towards
implementation simplicity, at the expense of performance. This is also the
reason for omitting alignment requirements; a block cannot be safely overlaid in
memory by a native struct, all reads must go through accessor calls.

## Contents

The specification is split into two separate documents:

* [Codec](wire-format-codec.md) defines the wire format, its structure and
  properties.
* [Schema](wire-format-schema.md) defines the logical data types and their
  encoding, and prescribes a schema language.
