//! Validated programmatic construction of deterministic Quadlet documents.
//!
//! This module owns native section and key spelling, repeated-entry rules, physical-line safety,
//! deterministic section order, and parse-back validation. Entry values remain exact authored
//! values: callers are responsible for key-specific semantic validity, while future focused value
//! encoders can provide stronger construction APIs without changing the document builder.

mod deferred;
pub use deferred::{
    ContainerEnvironmentName, DeferredValueError, DeferredWord, DeferredWordPart, ServiceEnvironmentAssignment,
    ServiceEnvironmentFile, ServiceEnvironmentName,
};

use std::{collections::BTreeSet, error::Error, fmt};

use crate::{
    diagnostic::Diagnostic,
    model::{
        ArtifactKey, BuildKey, ContainerKey, EntryKind, ImageKey, KubeKey, NetworkKey, PodKey, QuadletDocument,
        QuadletKey, QuadletParseResult, QuadletUnitType, SectionKind, SystemdUnitKey, TypedModelError, VolumeKey,
    },
    source::SourceId,
};

/// An exact, single-physical-line native Quadlet value.
///
/// The value is retained exactly. It may contain native systemd quoting and specifiers, but it may
/// not contain line endings or NUL bytes. This type enforces physical-line safety only; it does
/// not validate command arguments, environment assignments, lifecycle values, mount options, or
/// other key-specific semantics.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct EntryValue(String);

impl EntryValue {
    /// Creates an exact native value that fits on one physical line.
    ///
    /// # Errors
    ///
    /// Returns [`RenderError::InvalidValue`] when the value contains a line ending or NUL byte.
    pub fn new(value: impl Into<String>) -> Result<Self, RenderError> {
        let value = value.into();
        if value.bytes().any(|byte| matches!(byte, 0 | b'\n' | b'\r')) {
            return Err(RenderError::InvalidValue);
        }
        Ok(Self(value))
    }

    /// Returns the exact native spelling.
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

/// A validated inert vendor section name beginning with ASCII `X-`.
///
/// The suffix starts with an ASCII alphanumeric byte and otherwise contains only
/// ASCII alphanumeric bytes, dots, underscores, or hyphens.
#[derive(Clone, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub struct XSectionName(String);

impl XSectionName {
    /// Validates a native extension section name without retaining it in errors.
    ///
    /// # Errors
    /// Returns [`RenderError::InvalidExtensionSection`] for an invalid name.
    pub fn new(name: impl Into<String>) -> Result<Self, RenderError> {
        let name = name.into();
        let suffix = name.strip_prefix("X-").ok_or(RenderError::InvalidExtensionSection)?;
        if suffix.is_empty()
            || !suffix.as_bytes()[0].is_ascii_alphanumeric()
            || !suffix
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-'))
        {
            return Err(RenderError::InvalidExtensionSection);
        }
        Ok(Self(name))
    }

    /// Returns the validated section name without brackets.
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

/// Exact protected extension text that cannot introduce a physical line or continuation.
///
/// Debug output redacts the value. Explicit access and rendered output retain it.
/// This type does not interpret JSON, specifiers, or vendor semantics.
#[derive(Clone, Eq, PartialEq)]
pub struct ExtensionValue(String);

impl ExtensionValue {
    /// Creates an exact single-physical-line extension value.
    ///
    /// # Errors
    /// Returns [`RenderError::InvalidExtensionValue`] for NUL, CR, LF, or a final
    /// backslash (including before trailing whitespace). Errors never retain input.
    pub fn new(value: impl Into<String>) -> Result<Self, RenderError> {
        let value = value.into();
        if value.bytes().any(|byte| matches!(byte, 0 | b'\n' | b'\r')) || value.trim_end().ends_with('\\') {
            return Err(RenderError::InvalidExtensionValue);
        }
        Ok(Self(value))
    }

    /// Explicitly returns the exact protected value.
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl fmt::Debug for ExtensionValue {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("ExtensionValue(<redacted sensitive value>)")
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
struct ExtensionEntry {
    section: XSectionName,
    key: String,
    value: ExtensionValue,
}

/// One literal assignment for a container `Environment=` entry.
///
/// This focused construction boundary accepts one ASCII environment name and one literal
/// single-line Unicode value. It writes the whole assignment in systemd double quotes and escapes
/// only the quote and backslash characters required inside those quotes. It deliberately does not
/// decode authored environment entries, expand specifiers, split assignment lists, apply resets,
/// or interpret command arguments.
#[derive(Clone, Eq, PartialEq)]
pub struct EnvironmentAssignment {
    name: String,
    value: String,
    rendered: String,
}

impl fmt::Debug for EnvironmentAssignment {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter
            .debug_struct("EnvironmentAssignment")
            .field("name", &self.name)
            .field("value", &"<redacted environment value>")
            .field("rendered", &"<redacted environment assignment>")
            .finish()
    }
}

impl EnvironmentAssignment {
    /// Creates one literal `Environment=` assignment.
    ///
    /// The name must match ASCII `[A-Za-z_][A-Za-z0-9_]*`. The value may be empty, but rejects
    /// NUL, physical line endings, other control characters, and `%` until specifier semantics
    /// have focused evidence.
    ///
    /// # Errors
    ///
    /// Returns the category of invalid name or value in [`EnvironmentAssignmentError`].
    pub fn new(name: impl Into<String>, value: impl Into<String>) -> Result<Self, EnvironmentAssignmentError> {
        let name = name.into();
        if !is_environment_name(&name) {
            return Err(EnvironmentAssignmentError::InvalidName);
        }

        let value = value.into();
        for character in value.chars() {
            match character {
                '\0' => return Err(EnvironmentAssignmentError::Nul),
                '\r' => return Err(EnvironmentAssignmentError::CarriageReturn),
                '\n' => return Err(EnvironmentAssignmentError::LineFeed),
                '%' => return Err(EnvironmentAssignmentError::Specifier),
                _ if character.is_control() => return Err(EnvironmentAssignmentError::ControlCharacter),
                _ => {}
            }
        }

        let escaped = value.replace('\\', "\\\\").replace('"', "\\\"");
        let rendered = format!("\"{name}={escaped}\"");
        Ok(Self { name, value, rendered })
    }

    /// Returns the validated assignment name.
    #[must_use]
    pub fn name(&self) -> &str {
        &self.name
    }

    /// Returns the exact literal value before systemd quoting.
    #[must_use]
    pub fn value(&self) -> &str {
        &self.value
    }

    /// Returns the exact generated native `Environment=` value.
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.rendered
    }
}

impl From<EnvironmentAssignment> for EntryValue {
    fn from(assignment: EnvironmentAssignment) -> Self {
        Self(assignment.rendered)
    }
}

/// One non-empty group of validated container `Environment=` assignments.
///
/// The group accepts only existing [`EnvironmentAssignment`] values, so it neither reparses nor
/// revalidates names and literal values. It renders those already quoted whole assignments in
/// insertion order, separated by one ASCII space, for one physical `Environment=` entry.
#[derive(Clone, Eq, PartialEq)]
pub struct EnvironmentAssignments {
    assignments: Vec<EnvironmentAssignment>,
    rendered: String,
}

impl fmt::Debug for EnvironmentAssignments {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter
            .debug_struct("EnvironmentAssignments")
            .field("assignment_count", &self.assignments.len())
            .field("rendered", &"<redacted environment assignments>")
            .finish()
    }
}

impl EnvironmentAssignments {
    /// Creates one non-empty group from validated assignments.
    ///
    /// # Errors
    ///
    /// Returns [`EnvironmentAssignmentsError::Empty`] when no assignment is supplied.
    pub fn new(
        assignments: impl IntoIterator<Item = EnvironmentAssignment>,
    ) -> Result<Self, EnvironmentAssignmentsError> {
        let assignments: Vec<_> = assignments.into_iter().collect();
        if assignments.is_empty() {
            return Err(EnvironmentAssignmentsError::Empty);
        }
        let rendered = assignments
            .iter()
            .map(EnvironmentAssignment::as_str)
            .collect::<Vec<_>>()
            .join(" ");
        Ok(Self { assignments, rendered })
    }

    /// Returns the validated assignments in their rendered order.
    #[must_use]
    pub fn assignments(&self) -> &[EnvironmentAssignment] {
        &self.assignments
    }

    /// Iterates over the validated assignments in their rendered order.
    #[must_use = "iterators are lazy and do nothing unless consumed"]
    pub fn iter(&self) -> impl ExactSizeIterator<Item = &EnvironmentAssignment> {
        self.assignments.iter()
    }

    /// Returns the exact generated native `Environment=` value.
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.rendered
    }
}

impl From<EnvironmentAssignments> for EntryValue {
    fn from(assignments: EnvironmentAssignments) -> Self {
        Self(assignments.rendered)
    }
}

/// An explicit empty container `Environment=` directive.
///
/// This zero-sized marker emits one blank physical native value. It does not decode authored
/// values, apply the target's reset behavior, select effective variables, or inspect an
/// environment.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub struct EnvironmentReset {
    _private: (),
}

impl EnvironmentReset {
    /// Creates an explicit blank `Environment=` directive.
    #[must_use]
    pub const fn new() -> Self {
        Self { _private: () }
    }

    /// Returns the exact generated native value: an empty string.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        ""
    }
}

impl From<EnvironmentReset> for EntryValue {
    fn from(_: EnvironmentReset) -> Self {
        Self(String::new())
    }
}

/// One validated physical container `Environment=` directive in a generation plan.
#[derive(Clone, Eq, PartialEq)]
#[non_exhaustive]
pub enum ContainerEnvironmentDirective {
    /// One independently emitted literal assignment.
    Assignment(EnvironmentAssignment),
    /// One physical directive containing a non-empty ordered assignment group.
    Assignments(EnvironmentAssignments),
    /// One blank directive that resets the effective literal projection.
    Reset(EnvironmentReset),
}

impl fmt::Debug for ContainerEnvironmentDirective {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Assignment(_) => formatter.write_str("Assignment(<redacted environment assignment>)"),
            Self::Assignments(assignments) => formatter
                .debug_struct("Assignments")
                .field("assignment_count", &assignments.assignments.len())
                .field("values", &"<redacted environment assignments>")
                .finish(),
            Self::Reset(_) => formatter.write_str("Reset"),
        }
    }
}

/// Ordered, builder-owned container environment directives and their effective literal lookup.
///
/// The plan preserves every physical directive in insertion order. Its effective projection is
/// intentionally available only through explicit name lookup and opaque membership/count helpers:
/// groups apply left-to-right,
/// later names win, a reset clears earlier names, and an empty value remains `Some("")`.
/// Authored parsing, systemd specifier/continuation handling, manager expansion, environment-file
/// loading, secret lookup, and runtime behavior remain outside this construction API.
#[derive(Clone, Default, Eq, PartialEq)]
pub struct ContainerEnvironmentPlan {
    directives: Vec<ContainerEnvironmentDirective>,
}

impl ContainerEnvironmentPlan {
    /// Creates an empty environment plan.
    #[must_use]
    pub const fn new() -> Self {
        Self { directives: Vec::new() }
    }

    /// Appends one independently emitted literal assignment.
    pub fn push_assignment(&mut self, assignment: EnvironmentAssignment) {
        self.directives
            .push(ContainerEnvironmentDirective::Assignment(assignment));
    }

    /// Appends one physical directive containing a non-empty ordered assignment group.
    pub fn push_assignments(&mut self, assignments: EnvironmentAssignments) {
        self.directives
            .push(ContainerEnvironmentDirective::Assignments(assignments));
    }

    /// Appends one blank reset directive.
    pub fn push_reset(&mut self) {
        self.directives
            .push(ContainerEnvironmentDirective::Reset(EnvironmentReset::new()));
    }

    /// Returns the original physical directives in insertion order.
    #[must_use]
    pub fn directives(&self) -> &[ContainerEnvironmentDirective] {
        &self.directives
    }

    /// Returns an opt-in deterministic plan ordered by assignment name within reset boundaries.
    ///
    /// Assignment groups are expanded to individual directives. Sorting is stable, so repeated
    /// assignments for the same name retain their original last-wins order. Explicit resets stay
    /// in their authored positions and divide independently sorted segments. The original plan is
    /// unchanged.
    ///
    /// Parsed and canonical source rendering never calls this method: source-owned repetition,
    /// grouping, quoting, and order remain lossless. This helper is only for caller-owned literal
    /// generation plans whose cross-name order has no authored significance.
    #[must_use]
    pub fn sorted_by_name(&self) -> Self {
        fn flush(assignments: &mut Vec<EnvironmentAssignment>, directives: &mut Vec<ContainerEnvironmentDirective>) {
            assignments.sort_by(|left, right| left.name().cmp(right.name()));
            directives.extend(assignments.drain(..).map(ContainerEnvironmentDirective::Assignment));
        }

        let mut directives = Vec::with_capacity(self.directives.len());
        let mut assignments = Vec::new();
        for directive in &self.directives {
            match directive {
                ContainerEnvironmentDirective::Assignment(assignment) => {
                    assignments.push(assignment.clone());
                }
                ContainerEnvironmentDirective::Assignments(group) => {
                    assignments.extend(group.iter().cloned());
                }
                ContainerEnvironmentDirective::Reset(reset) => {
                    flush(&mut assignments, &mut directives);
                    directives.push(ContainerEnvironmentDirective::Reset(*reset));
                }
            }
        }
        flush(&mut assignments, &mut directives);
        Self { directives }
    }

    /// Returns the effective literal value for one explicitly requested name.
    ///
    /// This projection does not expose map iteration order. It applies only the validated literal
    /// assignments owned by this plan and does not inspect authored directives or the environment.
    #[must_use]
    pub fn get(&self, name: &str) -> Option<&str> {
        let mut effective = None;
        for directive in &self.directives {
            match directive {
                ContainerEnvironmentDirective::Assignment(assignment) => {
                    if assignment.name() == name {
                        effective = Some(assignment.value());
                    }
                }
                ContainerEnvironmentDirective::Assignments(assignments) => {
                    for assignment in assignments.iter() {
                        if assignment.name() == name {
                            effective = Some(assignment.value());
                        }
                    }
                }
                ContainerEnvironmentDirective::Reset(_) => effective = None,
            }
        }
        effective
    }

    /// Reports whether one explicitly requested name is present in the effective projection.
    #[must_use]
    pub fn contains(&self, name: &str) -> bool {
        self.get(name).is_some()
    }

    /// Returns the number of distinct names in the effective literal projection.
    ///
    /// This count exposes no name or iteration-order API. Use [`Self::directives`] when the number
    /// of physical directives is required.
    #[must_use]
    pub fn len(&self) -> usize {
        let mut names = BTreeSet::new();
        for directive in &self.directives {
            match directive {
                ContainerEnvironmentDirective::Assignment(assignment) => {
                    names.insert(assignment.name());
                }
                ContainerEnvironmentDirective::Assignments(assignments) => {
                    names.extend(assignments.iter().map(EnvironmentAssignment::name));
                }
                ContainerEnvironmentDirective::Reset(_) => names.clear(),
            }
        }
        names.len()
    }

    /// Reports whether the effective literal projection contains no names.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

impl fmt::Debug for ContainerEnvironmentPlan {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter
            .debug_struct("ContainerEnvironmentPlan")
            .field("directives", &self.directives)
            .finish()
    }
}

/// Invalid construction of [`EnvironmentAssignments`].
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[non_exhaustive]
pub enum EnvironmentAssignmentsError {
    /// A grouped `Environment=` entry requires at least one assignment.
    Empty,
}

impl fmt::Display for EnvironmentAssignmentsError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Empty => formatter.write_str("an environment assignment group must not be empty"),
        }
    }
}

impl Error for EnvironmentAssignmentsError {}

/// Invalid input to [`EnvironmentAssignment::new`].
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[non_exhaustive]
pub enum EnvironmentAssignmentError {
    /// The assignment name does not match ASCII `[A-Za-z_][A-Za-z0-9_]*`.
    InvalidName,
    /// The literal value contains a NUL byte.
    Nul,
    /// The literal value contains a carriage return.
    CarriageReturn,
    /// The literal value contains a line feed.
    LineFeed,
    /// The literal value contains another Unicode control character.
    ControlCharacter,
    /// The literal value contains a systemd specifier introducer.
    Specifier,
}

impl fmt::Display for EnvironmentAssignmentError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidName => formatter.write_str("environment names must match ASCII [A-Za-z_][A-Za-z0-9_]*"),
            Self::Nul => formatter.write_str("environment values must not contain NUL bytes"),
            Self::CarriageReturn => formatter.write_str("environment values must not contain carriage returns"),
            Self::LineFeed => formatter.write_str("environment values must not contain line feeds"),
            Self::ControlCharacter => formatter.write_str("environment values must not contain control characters"),
            Self::Specifier => formatter.write_str("environment values must not contain systemd specifiers"),
        }
    }
}

impl Error for EnvironmentAssignmentError {}

fn is_environment_name(name: &str) -> bool {
    let mut bytes = name.bytes();
    matches!(bytes.next(), Some(byte) if byte.is_ascii_alphabetic() || byte == b'_')
        && bytes.all(|byte| byte.is_ascii_alphanumeric() || byte == b'_')
}

/// Safely constructible process-ID limit for a container.
///
/// This helper covers only the documented unlimited spelling (`-1`) and positive finite values
/// written as nonzero ASCII decimal text. It deliberately does not parse the decimal into a Rust
/// integer, so large values and leading zeros retain their exact spelling without overflow.
/// Parsed and raw [`EntryValue`] inputs remain uninterpreted, so authored zero and noncanonical
/// values can still be preserved.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct PidsLimit(String);

impl PidsLimit {
    /// Creates an unlimited process-ID limit rendered as `-1`.
    #[must_use]
    pub fn unlimited() -> Self {
        Self("-1".to_owned())
    }

    /// Creates a positive finite process-ID limit from exact ASCII decimal spelling.
    ///
    /// # Errors
    ///
    /// Returns [`PidsLimitError::Empty`] for empty text, [`PidsLimitError::NonDecimal`] for any
    /// non-ASCII-digit byte, and [`PidsLimitError::Zero`] when every digit is zero.
    pub fn finite(limit: impl Into<String>) -> Result<Self, PidsLimitError> {
        let limit = limit.into();
        if limit.is_empty() {
            return Err(PidsLimitError::Empty);
        }
        if !limit.bytes().all(|byte| byte.is_ascii_digit()) {
            return Err(PidsLimitError::NonDecimal);
        }
        if !limit.bytes().any(|byte| byte != b'0') {
            return Err(PidsLimitError::Zero);
        }
        Ok(Self(limit))
    }

    /// Returns the exact native spelling.
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl From<PidsLimit> for EntryValue {
    fn from(limit: PidsLimit) -> Self {
        Self(limit.0)
    }
}

/// Invalid input to [`PidsLimit::finite`].
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[non_exhaustive]
pub enum PidsLimitError {
    /// The finite decimal spelling is empty.
    Empty,
    /// The finite spelling contains a byte other than an ASCII decimal digit.
    NonDecimal,
    /// Zero is deliberately outside the typed construction contract.
    Zero,
}

impl fmt::Display for PidsLimitError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Empty => formatter.write_str("a finite process-ID limit must not be empty"),
            Self::NonDecimal => formatter.write_str("a finite process-ID limit must contain only ASCII decimal digits"),
            Self::Zero => formatter.write_str("a finite process-ID limit must be positive"),
        }
    }
}

impl Error for PidsLimitError {}

/// Safely constructible native shared-memory size for a container or pod.
///
/// The exact spelling is retained without parsing into a machine integer. Accepted values contain
/// a non-negative ASCII-decimal amount followed by no unit or one lowercase native unit: `b`,
/// `k`, `m`, or `g`. Leading zeros and arbitrary-precision amounts remain unchanged. Parsed and
/// raw [`EntryValue`] inputs remain uninterpreted.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct ShmSize(String);

impl ShmSize {
    /// Creates a shared-memory size from exact native spelling.
    ///
    /// # Errors
    ///
    /// Returns [`ShmSizeError::Empty`] for empty text and [`ShmSizeError::InvalidFormat`] unless
    /// the value is an ASCII-decimal amount with an optional lowercase `b`, `k`, `m`, or `g` unit.
    pub fn new(size: impl Into<String>) -> Result<Self, ShmSizeError> {
        let size = size.into();
        if size.is_empty() {
            return Err(ShmSizeError::Empty);
        }
        let amount = match size.as_bytes().last() {
            Some(b'b' | b'k' | b'm' | b'g') => &size[..size.len() - 1],
            _ => size.as_str(),
        };
        if amount.is_empty() || !amount.bytes().all(|byte| byte.is_ascii_digit()) {
            return Err(ShmSizeError::InvalidFormat);
        }
        Ok(Self(size))
    }

    /// Creates Podman's documented explicit unlimited shared-memory value, `0`.
    #[must_use]
    pub fn unlimited() -> Self {
        Self("0".to_owned())
    }

    /// Returns whether the exact spelling denotes a zero amount, Podman's documented unlimited value.
    #[must_use]
    pub fn is_unlimited(&self) -> bool {
        let amount = match self.0.as_bytes().last() {
            Some(b'b' | b'k' | b'm' | b'g') => &self.0[..self.0.len() - 1],
            _ => self.0.as_str(),
        };
        amount.bytes().all(|byte| byte == b'0')
    }

    /// Returns the exact native spelling.
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl From<ShmSize> for EntryValue {
    fn from(size: ShmSize) -> Self {
        Self(size.0)
    }
}

/// Invalid input to [`ShmSize::new`].
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[non_exhaustive]
pub enum ShmSizeError {
    /// The shared-memory size is empty.
    Empty,
    /// The value is not an ASCII-decimal amount with an optional supported lowercase unit.
    InvalidFormat,
}

impl fmt::Display for ShmSizeError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Empty => formatter.write_str("a shared-memory size must not be empty"),
            Self::InvalidFormat => formatter
                .write_str("a shared-memory size must be an ASCII decimal amount with optional unit b, k, m, or g"),
        }
    }
}

impl Error for ShmSizeError {}

/// Safely constructible native memory limit for a container.
///
/// The exact spelling is retained without parsing into a machine integer. Accepted values contain
/// a positive ASCII-decimal amount followed by no unit or one lowercase native unit: `b`, `k`,
/// `m`, or `g`. Leading zeros and arbitrary-precision amounts remain unchanged. Parsed and raw
/// [`EntryValue`] inputs remain uninterpreted.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Memory(String);

impl Memory {
    /// Creates a positive memory limit from exact native spelling.
    ///
    /// # Errors
    ///
    /// Returns [`MemoryError::Empty`] for empty text, [`MemoryError::InvalidFormat`] unless the
    /// value is an ASCII-decimal amount with an optional lowercase `b`, `k`, `m`, or `g` unit,
    /// and [`MemoryError::Zero`] when every amount digit is zero.
    pub fn new(memory: impl Into<String>) -> Result<Self, MemoryError> {
        let memory = memory.into();
        if memory.is_empty() {
            return Err(MemoryError::Empty);
        }
        let amount = match memory.as_bytes().last() {
            Some(b'b' | b'k' | b'm' | b'g') => &memory[..memory.len() - 1],
            _ => memory.as_str(),
        };
        if amount.is_empty() || !amount.bytes().all(|byte| byte.is_ascii_digit()) {
            return Err(MemoryError::InvalidFormat);
        }
        if !amount.bytes().any(|byte| byte != b'0') {
            return Err(MemoryError::Zero);
        }
        Ok(Self(memory))
    }

    /// Returns the exact native spelling.
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl From<Memory> for EntryValue {
    fn from(memory: Memory) -> Self {
        Self(memory.0)
    }
}

/// Invalid input to [`Memory::new`].
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[non_exhaustive]
pub enum MemoryError {
    /// The memory-limit spelling is empty.
    Empty,
    /// The value is not an ASCII-decimal amount with an optional supported lowercase unit.
    InvalidFormat,
    /// A memory limit must be positive.
    Zero,
}

impl fmt::Display for MemoryError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Empty => formatter.write_str("a memory limit must not be empty"),
            Self::InvalidFormat => {
                formatter.write_str("a memory limit must be an ASCII decimal amount with optional unit b, k, m, or g")
            }
            Self::Zero => formatter.write_str("a memory limit must be positive"),
        }
    }
}

impl Error for MemoryError {}

/// Generic systemd section supported in generated Quadlet files.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[non_exhaustive]
pub enum SystemdSection {
    /// The generic `[Unit]` section.
    Unit,
    /// The generic `[Service]` section.
    Service,
    /// The generic `[Install]` section.
    Install,
}

impl SystemdSection {
    const fn kind(self) -> SectionKind {
        match self {
            Self::Unit => SectionKind::Unit,
            Self::Service => SectionKind::Service,
            Self::Install => SectionKind::Install,
        }
    }
}

#[derive(Clone, Eq, PartialEq)]
enum GeneratedValue {
    Native(EntryValue),
    Protected(String),
}
impl GeneratedValue {
    fn as_str(&self) -> &str {
        match self {
            Self::Native(value) => value.as_str(),
            Self::Protected(value) => value,
        }
    }
}
impl fmt::Debug for GeneratedValue {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Native(value) => value.fmt(f),
            Self::Protected(_) => f.write_str("<redacted protected value>"),
        }
    }
}
impl From<EntryValue> for GeneratedValue {
    fn from(value: EntryValue) -> Self {
        Self::Native(value)
    }
}

#[derive(Clone, Eq, PartialEq)]
struct GeneratedEntry {
    section: SectionKind,
    kind: EntryKind,
    key: String,
    value: GeneratedValue,
}

impl fmt::Debug for GeneratedEntry {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        let mut debug = formatter.debug_struct("GeneratedEntry");
        debug
            .field("section", &self.section)
            .field("kind", &self.kind)
            .field("key", &self.key);
        if self.kind.has_sensitive_value()
            || (self.section == SectionKind::Service && matches!(self.key.as_str(), "Environment" | "EnvironmentFile"))
        {
            debug.field("value", &"<redacted sensitive value>")
        } else {
            debug.field("value", &self.value)
        };
        debug.finish()
    }
}

/// Ordered builder for one supported Quadlet document.
///
/// Native entries use typed keys and must match the selected unit type. Repeated keys retain
/// insertion order; duplicate singleton native keys are rejected. Generated sections use the
/// deterministic order `[Unit]`, `[Quadlet]`, the selected native section, `[Service]`, and
/// `[Install]`, followed by lexical X-section groups.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct QuadletDocumentBuilder {
    unit_type: QuadletUnitType,
    entries: Vec<GeneratedEntry>,
    extension_entries: Vec<ExtensionEntry>,
}

impl QuadletDocumentBuilder {
    /// Creates an empty document with the selected required native section.
    #[must_use]
    pub const fn new(unit_type: QuadletUnitType) -> Self {
        Self {
            unit_type,
            entries: Vec::new(),
            extension_entries: Vec::new(),
        }
    }

    /// Returns the selected native unit type.
    #[must_use]
    pub const fn unit_type(&self) -> QuadletUnitType {
        self.unit_type
    }

    /// Appends a typed `[Container]` entry.
    ///
    /// # Errors
    ///
    /// Returns [`RenderError::WrongUnitType`] for a non-container document and
    /// [`RenderError::DuplicateSingleton`] for a repeated singleton key.
    pub fn push_container(&mut self, key: ContainerKey, value: EntryValue) -> Result<(), RenderError> {
        let attempted = container_key_name(key);
        if let Some(existing) = match key {
            ContainerKey::ReloadCmd => self.entries.iter().find_map(|entry| {
                (entry.kind == EntryKind::Container(ContainerKey::ReloadSignal)).then_some("ReloadSignal")
            }),
            ContainerKey::ReloadSignal => self
                .entries
                .iter()
                .find_map(|entry| (entry.kind == EntryKind::Container(ContainerKey::ReloadCmd)).then_some("ReloadCmd")),
            _ => None,
        } {
            return Err(RenderError::ConflictingSingletons {
                existing: existing.to_owned(),
                attempted: attempted.to_owned(),
            });
        }
        self.push_native(
            QuadletUnitType::Container,
            SectionKind::Container,
            EntryKind::Container(key),
            container_key_name(key),
            value,
        )
    }

    /// Appends one focused literal container `Environment=` assignment.
    ///
    /// This convenience method is equivalent to passing an [`EnvironmentAssignment`] converted
    /// into [`EntryValue`] to [`Self::push_container`]. Repetition remains native and ordered.
    ///
    /// # Errors
    ///
    /// Returns [`RenderError::WrongUnitType`] for a non-container document.
    pub fn push_container_environment(&mut self, assignment: EnvironmentAssignment) -> Result<(), RenderError> {
        self.push_container(ContainerKey::Environment, assignment.into())
    }

    /// Appends one focused group of literal container `Environment=` assignments.
    ///
    /// One call emits one physical native entry. The group's validated assignments remain in
    /// order inside that entry; repeated calls remain native and ordered relative to single
    /// assignment calls and other container directives.
    ///
    /// # Errors
    ///
    /// Returns [`RenderError::WrongUnitType`] for a non-container document.
    pub fn push_container_environment_assignments(
        &mut self,
        assignments: EnvironmentAssignments,
    ) -> Result<(), RenderError> {
        self.push_container(ContainerKey::Environment, assignments.into())
    }

    /// Appends one explicit blank container `Environment=` directive.
    ///
    /// The directive stays at this call position. This method does not apply reset behavior or
    /// inspect effective environment values.
    ///
    /// # Errors
    ///
    /// Returns [`RenderError::WrongUnitType`] for a non-container document.
    pub fn push_container_environment_reset(&mut self) -> Result<(), RenderError> {
        self.push_container(ContainerKey::Environment, EnvironmentReset::new().into())
    }

    /// Appends every physical directive from a validated container environment plan.
    ///
    /// Assignment, group, and reset directives retain their original order and grouping. The
    /// builder does not emit the plan's effective projection or otherwise combine directives.
    ///
    /// # Errors
    ///
    /// Returns [`RenderError::WrongUnitType`] for a non-container document. In that case no plan
    /// directive is appended.
    pub fn push_container_environment_plan(&mut self, plan: &ContainerEnvironmentPlan) -> Result<(), RenderError> {
        if self.unit_type != QuadletUnitType::Container {
            return Err(RenderError::WrongUnitType {
                document: self.unit_type,
                entry: QuadletUnitType::Container,
            });
        }
        for directive in plan.directives() {
            match directive {
                ContainerEnvironmentDirective::Assignment(assignment) => {
                    self.push_container_environment(assignment.clone())?;
                }
                ContainerEnvironmentDirective::Assignments(assignments) => {
                    self.push_container_environment_assignments(assignments.clone())?;
                }
                ContainerEnvironmentDirective::Reset(_) => self.push_container_environment_reset()?,
            }
        }
        Ok(())
    }

    /// Appends a typed `[Pod]` entry.
    ///
    /// # Errors
    ///
    /// Returns [`RenderError::WrongUnitType`] for a non-pod document and
    /// [`RenderError::DuplicateSingleton`] for a repeated singleton key.
    pub fn push_pod(&mut self, key: PodKey, value: EntryValue) -> Result<(), RenderError> {
        self.push_native(
            QuadletUnitType::Pod,
            SectionKind::Pod,
            EntryKind::Pod(key),
            pod_key_name(key),
            value,
        )
    }

    /// Appends a typed `[Network]` entry.
    ///
    /// # Errors
    ///
    /// Returns [`RenderError::WrongUnitType`] for a non-network document and
    /// [`RenderError::DuplicateSingleton`] for a repeated singleton key.
    pub fn push_network(&mut self, key: NetworkKey, value: EntryValue) -> Result<(), RenderError> {
        self.push_native(
            QuadletUnitType::Network,
            SectionKind::Network,
            EntryKind::Network(key),
            network_key_name(key),
            value,
        )
    }

    /// Appends a typed `[Volume]` entry.
    ///
    /// # Errors
    ///
    /// Returns [`RenderError::WrongUnitType`] for a non-volume document and
    /// [`RenderError::DuplicateSingleton`] for a repeated singleton key.
    pub fn push_volume(&mut self, key: VolumeKey, value: EntryValue) -> Result<(), RenderError> {
        self.push_native(
            QuadletUnitType::Volume,
            SectionKind::Volume,
            EntryKind::Volume(key),
            volume_key_name(key),
            value,
        )
    }

    /// Appends a typed `[Build]` entry.
    ///
    /// `ImageTag`, `File`, `Network`, `Label`, `BuildArg`, `Secret`, `GroupAdd`, `DNS`, `DNSOption`, `DNSSearch`,
    /// `Annotation`, `Environment`, `ContainersConfModule`, `GlobalArgs`, `Volume`, and `PodmanArgs` entries remain repeatable and ordered; `SetWorkingDirectory`, `Target`, `Arch`, `Variant`,
    /// `Pull`, `Retry`, `RetryDelay`, `TLSVerify`, `ForceRM`, `AuthFile`, `IgnoreFile`, and `ServiceName` are singletons. Values are exact
    /// physical-line-safe native text and are not interpreted by the builder.
    ///
    /// # Errors
    ///
    /// Returns [`RenderError::WrongUnitType`] for a non-build document and
    /// [`RenderError::DuplicateSingleton`] for a repeated singleton Build key.
    pub fn push_build(&mut self, key: BuildKey, value: EntryValue) -> Result<(), RenderError> {
        self.push_native(
            QuadletUnitType::Build,
            SectionKind::Build,
            EntryKind::Build(key),
            build_key_name(key),
            value,
        )
    }

    /// Appends a typed `[Image]` entry.
    ///
    /// `ContainersConfModule`, `GlobalArgs`, and `PodmanArgs` entries remain repeatable and ordered. All other Image keys, including `OS`, are
    /// singletons. `Creds` and `DecryptionKey` are debug-redacted after key assignment, while
    /// explicit rendering and raw-value access remain exact. Values are exact physical-line-safe
    /// native text and are not interpreted by the builder; it does not read paths or modules, parse configuration,
    /// validate a CLI, or model pull, runtime, graph, or conversion semantics.
    ///
    /// # Errors
    ///
    /// Returns [`RenderError::WrongUnitType`] for a non-image document and
    /// [`RenderError::DuplicateSingleton`] only for a repeated singleton Image key.
    pub fn push_image(&mut self, key: ImageKey, value: EntryValue) -> Result<(), RenderError> {
        self.push_native(
            QuadletUnitType::Image,
            SectionKind::Image,
            EntryKind::Image(key),
            image_key_name(key),
            value,
        )
    }

    /// Appends a typed `[Kube]` entry.
    ///
    /// `AutoUpdate`, `ConfigMap`, `ContainersConfModule`, `GlobalArgs`, `LogOpt`, `RemapGid`,
    /// `RemapUid`, `Network`,
    /// `PodmanArgs`, `PublishPort`, and required `Yaml` entries remain repeatable and ordered. All other Kube keys are
    /// singletons. Values are exact physical-line-safe native text; this builder neither reads
    /// files nor parses Kubernetes YAML, Podman arguments, ports, paths, or runtime behavior.
    ///
    /// # Errors
    ///
    /// Returns [`RenderError::WrongUnitType`] for a non-Kube document,
    /// [`RenderError::DuplicateSingleton`] for a repeated singleton Kube key, or
    /// [`RenderError::InvalidDocument`] when no nonblank required `Yaml=` source is present.
    pub fn push_kube(&mut self, key: KubeKey, value: EntryValue) -> Result<(), RenderError> {
        self.push_native(
            QuadletUnitType::Kube,
            SectionKind::Kube,
            EntryKind::Kube(key),
            kube_key_name(key),
            value,
        )
    }

    /// Appends a typed experimental `[Artifact]` entry.
    ///
    /// `ContainersConfModule`, `GlobalArgs`, and `PodmanArgs` entries remain repeatable and
    /// ordered. The required `Artifact` source and every other Artifact key are singletons.
    /// `Creds` and `DecryptionKey` are redacted only from repository-owned debug output;
    /// rendering and explicit raw-value access remain exact. Values remain physical-line-safe
    /// opaque native text: this builder does not access a registry or filesystem, parse
    /// credentials, select retry defaults, or perform an artifact pull.
    ///
    /// # Errors
    ///
    /// Returns [`RenderError::WrongUnitType`] for a non-artifact document,
    /// [`RenderError::DuplicateSingleton`] for a repeated singleton key, or
    /// [`RenderError::InvalidDocument`] when the required final `Artifact=` source is absent or
    /// blank at build time.
    pub fn push_artifact(&mut self, key: ArtifactKey, value: EntryValue) -> Result<(), RenderError> {
        self.push_native(
            QuadletUnitType::Artifact,
            SectionKind::Artifact,
            EntryKind::Artifact(key),
            artifact_key_name(key),
            value,
        )
    }

    /// Appends a shared `[Quadlet]` entry to any Quadlet unit type.
    ///
    /// # Errors
    ///
    /// Returns [`RenderError::DuplicateSingleton`] when `DefaultDependencies=` is repeated.
    pub fn push_quadlet(&mut self, key: QuadletKey, value: EntryValue) -> Result<(), RenderError> {
        self.push_generated(
            SectionKind::Quadlet,
            EntryKind::Quadlet(key),
            quadlet_key_name(key),
            value,
        )
    }

    /// Appends an inert extension entry, preserving repeated keys and entry order.
    ///
    /// Extension sections follow the standard sections, grouped in lexical name order.
    /// Only validated `X-*` sections are accepted; keys use ASCII alphanumeric bytes.
    ///
    /// # Errors
    /// Returns [`RenderError::InvalidExtensionKey`] for an empty or invalid key.
    /// The error never includes the attempted key or protected value.
    pub fn push_extension_entry(
        &mut self,
        section: XSectionName,
        key: impl Into<String>,
        value: ExtensionValue,
    ) -> Result<(), RenderError> {
        let key = key.into();
        if key.is_empty() || !key.bytes().all(|byte| byte.is_ascii_alphanumeric()) {
            return Err(RenderError::InvalidExtensionKey);
        }
        self.extension_entries.push(ExtensionEntry { section, key, value });
        Ok(())
    }

    /// Appends an open-ended entry to a generic systemd section.
    ///
    /// Generic entries retain insertion order and may repeat because their reset and list behavior
    /// is directive-specific and intentionally not guessed by this builder.
    ///
    /// # Errors
    ///
    /// Returns [`RenderError::InvalidKey`] when the key is not an ASCII alphanumeric directive
    /// name.
    pub fn push_systemd(
        &mut self,
        section: SystemdSection,
        key: impl Into<String>,
        value: EntryValue,
    ) -> Result<(), RenderError> {
        let key = key.into();
        if key.is_empty() || !key.bytes().all(|byte| byte.is_ascii_alphanumeric()) {
            return Err(RenderError::InvalidKey(key));
        }
        self.entries.push(GeneratedEntry {
            section: section.kind(),
            kind: EntryKind::GenericSystemd,
            key,
            value: value.into(),
        });
        Ok(())
    }

    /// Appends an evidence-backed dependency or ordering directive to `[Unit]`.
    ///
    /// These entries remain repeatable and retain insertion order. The value is an exact systemd
    /// unit-list spelling; this method does not resolve unit names or infer relationships between
    /// Quadlet source files.
    ///
    /// # Errors
    ///
    /// Returns the same errors as [`Self::push_systemd`].
    pub fn push_systemd_unit(&mut self, key: SystemdUnitKey, value: EntryValue) -> Result<(), RenderError> {
        self.push_generated(SectionKind::Unit, EntryKind::SystemdUnit(key), key.name(), value)
    }

    /// Renders, reparses, and validates the complete generated document.
    ///
    /// # Errors
    ///
    /// Returns [`RenderError::InvalidExtensionContext`] when native or systemd values
    /// end in continuation backslashes while extension sections are present.
    /// Returns [`RenderError::DeferredValue`] when an authored continuation could consume
    /// a protected deferred/provider boundary.
    /// Returns [`RenderError::InvalidDocument`] when native shape validation fails, or
    /// [`RenderError::TypedModel`] for an internal source-span consistency failure.
    pub fn build(&self, source_id: SourceId) -> Result<GeneratedQuadletDocument, RenderError> {
        // Existing exact native values permit authored continuation syntax. Do not
        // let that syntax consume a protected boundary and activate or reclassify its payload.
        if (!self.extension_entries.is_empty()
            || self
                .entries
                .iter()
                .any(|entry| matches!(entry.value, GeneratedValue::Protected(_))))
            && self
                .entries
                .iter()
                .any(|entry| entry.value.as_str().trim_end().ends_with('\\'))
        {
            return Err(if self.extension_entries.is_empty() {
                DeferredValueError::UnsafeContinuation.into()
            } else {
                RenderError::InvalidExtensionContext
            });
        }
        let text = self.render_text();
        let parsed = QuadletDocument::parse(self.unit_type, source_id, text).map_err(RenderError::TypedModel)?;
        if !parsed.is_valid() {
            let mut diagnostics = parsed.syntax().diagnostics().to_vec();
            diagnostics.extend_from_slice(parsed.model_diagnostics());
            return Err(RenderError::InvalidDocument(diagnostics));
        }
        Ok(GeneratedQuadletDocument { parsed })
    }

    fn push_native(
        &mut self,
        required: QuadletUnitType,
        section: SectionKind,
        kind: EntryKind,
        key: &'static str,
        value: EntryValue,
    ) -> Result<(), RenderError> {
        if self.unit_type != required {
            return Err(RenderError::WrongUnitType {
                document: self.unit_type,
                entry: required,
            });
        }
        self.push_generated(section, kind, key, value)
    }

    fn push_generated(
        &mut self,
        section: SectionKind,
        kind: EntryKind,
        key: &str,
        value: EntryValue,
    ) -> Result<(), RenderError> {
        if !kind.is_repeatable() && self.entries.iter().any(|entry| entry.kind == kind) {
            return Err(RenderError::DuplicateSingleton(key.to_owned()));
        }
        self.entries.push(GeneratedEntry {
            section,
            kind,
            key: key.to_owned(),
            value: value.into(),
        });
        Ok(())
    }

    fn render_text(&self) -> String {
        let native = self.unit_type.native_section();
        let sections = [
            SectionKind::Unit,
            SectionKind::Quadlet,
            native,
            SectionKind::Service,
            SectionKind::Install,
        ];
        let mut output = String::new();
        let mut wrote_section = false;

        for section in sections {
            let entries: Vec<_> = self.entries.iter().filter(|entry| entry.section == section).collect();
            if entries.is_empty() && section != native {
                continue;
            }
            if wrote_section {
                output.push('\n');
            }
            wrote_section = true;
            output.push('[');
            output.push_str(section_name(section));
            output.push_str("]\n");
            for entry in entries {
                output.push_str(&entry.key);
                output.push('=');
                output.push_str(entry.value.as_str());
                output.push('\n');
            }
        }
        let extension_sections: BTreeSet<_> = self.extension_entries.iter().map(|entry| &entry.section).collect();
        for section in extension_sections {
            output.push_str("\n[");
            output.push_str(section.as_str());
            output.push_str("]\n");
            for entry in self.extension_entries.iter().filter(|entry| &entry.section == section) {
                output.push_str(&entry.key);
                output.push('=');
                output.push_str(entry.value.as_str());
                output.push('\n');
            }
        }
        output
    }
}

/// Successfully generated and parse-back-validated Quadlet document.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct GeneratedQuadletDocument {
    parsed: QuadletParseResult,
}

impl GeneratedQuadletDocument {
    /// Returns the deterministic generated source text.
    #[must_use]
    pub fn text(&self) -> &str {
        self.parsed.syntax().document().render_preserved()
    }

    /// Returns the validated native typed document.
    #[must_use]
    pub const fn document(&self) -> &QuadletDocument {
        self.parsed.document()
    }

    /// Returns the complete syntax and model result.
    #[must_use]
    pub const fn parse_result(&self) -> &QuadletParseResult {
        &self.parsed
    }

    /// Decomposes the generated document into its complete parse result.
    #[must_use]
    pub fn into_parse_result(self) -> QuadletParseResult {
        self.parsed
    }
}

/// Failure while constructing or validating generated Quadlet source.
#[derive(Clone, Debug, Eq, PartialEq)]
#[non_exhaustive]
pub enum RenderError {
    /// A focused protected native value failed validation, without retaining input.
    DeferredValue(DeferredValueError),
    /// An extension section name did not satisfy the safe ASCII `X-*` grammar.
    InvalidExtensionSection,
    /// An extension key was empty or not ASCII alphanumeric.
    InvalidExtensionKey,
    /// An extension value could introduce a physical line or continuation.
    InvalidExtensionValue,
    /// A native or systemd value could continue into an extension section.
    InvalidExtensionContext,
    /// A native value contained a line ending or NUL byte.
    InvalidValue,
    /// A generic systemd key was empty or contained non-alphanumeric bytes.
    InvalidKey(String),
    /// A native key did not belong to the builder's selected unit type.
    WrongUnitType {
        /// Unit type selected for the document.
        document: QuadletUnitType,
        /// Unit type required by the attempted entry.
        entry: QuadletUnitType,
    },
    /// A singleton native key was added more than once.
    DuplicateSingleton(String),
    /// Two mutually exclusive singleton native keys were added to one document.
    ConflictingSingletons {
        /// Existing native key.
        existing: String,
        /// Attempted native key.
        attempted: String,
    },
    /// Generated source failed syntax or native-model validation.
    InvalidDocument(Vec<Diagnostic>),
    /// Parser-owned spans could not be interpreted consistently.
    TypedModel(TypedModelError),
}

impl RenderError {
    /// Returns validation diagnostics for an invalid generated document.
    #[must_use]
    pub fn diagnostics(&self) -> &[Diagnostic] {
        match self {
            Self::InvalidDocument(diagnostics) => diagnostics,
            _ => &[],
        }
    }
}

impl fmt::Display for RenderError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::DeferredValue(error) => error.fmt(formatter),
            Self::InvalidExtensionContext => formatter.write_str(
                "extension sections require native and systemd values without final continuation backslashes",
            ),
            Self::InvalidExtensionSection => formatter.write_str("invalid extension section name"),
            Self::InvalidExtensionKey => formatter.write_str("invalid extension key"),
            Self::InvalidExtensionValue => {
                formatter.write_str("extension values must fit on one physical line without continuation")
            }
            Self::InvalidValue => formatter.write_str("generated Quadlet values must fit on one physical line"),
            Self::InvalidKey(key) => write!(formatter, "invalid generic systemd key `{key}`"),
            Self::WrongUnitType { document, entry } => {
                write!(formatter, "cannot add a {entry:?} entry to a {document:?} document")
            }
            Self::DuplicateSingleton(key) => write!(formatter, "singleton Quadlet key `{key}` is repeated"),
            Self::ConflictingSingletons { existing, attempted } => {
                write!(
                    formatter,
                    "singleton Quadlet keys `{existing}` and `{attempted}` conflict"
                )
            }
            Self::InvalidDocument(diagnostics) => {
                write!(
                    formatter,
                    "generated Quadlet document has {} diagnostic(s)",
                    diagnostics.len()
                )
            }
            Self::TypedModel(error) => write!(formatter, "generated Quadlet model is inconsistent: {error}"),
        }
    }
}

impl From<DeferredValueError> for RenderError {
    fn from(error: DeferredValueError) -> Self {
        Self::DeferredValue(error)
    }
}

impl Error for RenderError {
    fn source(&self) -> Option<&(dyn Error + 'static)> {
        match self {
            Self::TypedModel(error) => Some(error),
            _ => None,
        }
    }
}

const fn container_key_name(key: ContainerKey) -> &'static str {
    match key {
        ContainerKey::AddHost => "AddHost",
        ContainerKey::Image => "Image",
        ContainerKey::Exec => "Exec",
        ContainerKey::Environment => "Environment",
        ContainerKey::EnvironmentFile => "EnvironmentFile",
        ContainerKey::Label => "Label",
        ContainerKey::Secret => "Secret",
        ContainerKey::PublishPort => "PublishPort",
        ContainerKey::Volume => "Volume",
        ContainerKey::Network => "Network",
        ContainerKey::Pod => "Pod",
        ContainerKey::HealthCmd => "HealthCmd",
        ContainerKey::Notify => "Notify",
        ContainerKey::HealthInterval => "HealthInterval",
        ContainerKey::HealthRetries => "HealthRetries",
        ContainerKey::HealthStartPeriod => "HealthStartPeriod",
        ContainerKey::HealthTimeout => "HealthTimeout",
        ContainerKey::PodmanArgs => "PodmanArgs",
        ContainerKey::User => "User",
        ContainerKey::Group => "Group",
        ContainerKey::UserNS => "UserNS",
        ContainerKey::GroupAdd => "GroupAdd",
        ContainerKey::WorkingDir => "WorkingDir",
        ContainerKey::ReadOnly => "ReadOnly",
        ContainerKey::Rootfs => "Rootfs",
        ContainerKey::ContainerName => "ContainerName",
        ContainerKey::Entrypoint => "Entrypoint",
        ContainerKey::RunInit => "RunInit",
        ContainerKey::StopSignal => "StopSignal",
        ContainerKey::StopTimeout => "StopTimeout",
        ContainerKey::Pull => "Pull",
        ContainerKey::PidsLimit => "PidsLimit",
        ContainerKey::HostName => "HostName",
        ContainerKey::ShmSize => "ShmSize",
        ContainerKey::DropCapability => "DropCapability",
        ContainerKey::AddCapability => "AddCapability",
        ContainerKey::Tmpfs => "Tmpfs",
        ContainerKey::Sysctl => "Sysctl",
        ContainerKey::Ulimit => "Ulimit",
        ContainerKey::AddDevice => "AddDevice",
        ContainerKey::Memory => "Memory",
        ContainerKey::DNS => "DNS",
        ContainerKey::DNSOption => "DNSOption",
        ContainerKey::DNSSearch => "DNSSearch",
        ContainerKey::ExposeHostPort => "ExposeHostPort",
        ContainerKey::Annotation => "Annotation",
        ContainerKey::AppArmor => "AppArmor",
        ContainerKey::NoNewPrivileges => "NoNewPrivileges",
        ContainerKey::SeccompProfile => "SeccompProfile",
        ContainerKey::SecurityLabelDisable => "SecurityLabelDisable",
        ContainerKey::SecurityLabelFileType => "SecurityLabelFileType",
        ContainerKey::SecurityLabelLevel => "SecurityLabelLevel",
        ContainerKey::SecurityLabelNested => "SecurityLabelNested",
        ContainerKey::SecurityLabelType => "SecurityLabelType",
        ContainerKey::Mask => "Mask",
        ContainerKey::Unmask => "Unmask",
        ContainerKey::LogDriver => "LogDriver",
        ContainerKey::LogOpt => "LogOpt",
        ContainerKey::IP => "IP",
        ContainerKey::IP6 => "IP6",
        ContainerKey::NetworkAlias => "NetworkAlias",
        ContainerKey::ReloadCmd => "ReloadCmd",
        ContainerKey::ReloadSignal => "ReloadSignal",
        ContainerKey::AutoUpdate => "AutoUpdate",
        ContainerKey::CgroupsMode => "CgroupsMode",
        ContainerKey::EnvironmentHost => "EnvironmentHost",
        ContainerKey::GIDMap => "GIDMap",
        ContainerKey::HttpProxy => "HttpProxy",
        ContainerKey::Mount => "Mount",
        ContainerKey::ReadOnlyTmpfs => "ReadOnlyTmpfs",
        ContainerKey::Retry => "Retry",
        ContainerKey::RetryDelay => "RetryDelay",
        ContainerKey::StartWithPod => "StartWithPod",
        ContainerKey::SubGIDMap => "SubGIDMap",
        ContainerKey::SubUIDMap => "SubUIDMap",
        ContainerKey::Timezone => "Timezone",
        ContainerKey::UIDMap => "UIDMap",
        ContainerKey::HealthOnFailure => "HealthOnFailure",
        ContainerKey::ContainersConfModule => "ContainersConfModule",
        ContainerKey::GlobalArgs => "GlobalArgs",
        ContainerKey::HealthLogDestination => "HealthLogDestination",
        ContainerKey::HealthMaxLogCount => "HealthMaxLogCount",
        ContainerKey::HealthMaxLogSize => "HealthMaxLogSize",
        ContainerKey::HealthStartupCmd => "HealthStartupCmd",
        ContainerKey::HealthStartupInterval => "HealthStartupInterval",
        ContainerKey::HealthStartupRetries => "HealthStartupRetries",
        ContainerKey::HealthStartupSuccess => "HealthStartupSuccess",
        ContainerKey::HealthStartupTimeout => "HealthStartupTimeout",
        ContainerKey::ImageVolume => "ImageVolume",
        ContainerKey::ServiceName => "ServiceName",
    }
}

const fn build_key_name(key: BuildKey) -> &'static str {
    match key {
        BuildKey::ImageTag => "ImageTag",
        BuildKey::SetWorkingDirectory => "SetWorkingDirectory",
        BuildKey::File => "File",
        BuildKey::Target => "Target",
        BuildKey::Network => "Network",
        BuildKey::Label => "Label",
        BuildKey::BuildArg => "BuildArg",
        BuildKey::Secret => "Secret",
        BuildKey::Arch => "Arch",
        BuildKey::Variant => "Variant",
        BuildKey::Pull => "Pull",
        BuildKey::PodmanArgs => "PodmanArgs",
        BuildKey::Retry => "Retry",
        BuildKey::RetryDelay => "RetryDelay",
        BuildKey::TLSVerify => "TLSVerify",
        BuildKey::ForceRM => "ForceRM",
        BuildKey::GroupAdd => "GroupAdd",
        BuildKey::DNS => "DNS",
        BuildKey::DNSOption => "DNSOption",
        BuildKey::DNSSearch => "DNSSearch",
        BuildKey::AuthFile => "AuthFile",
        BuildKey::IgnoreFile => "IgnoreFile",
        BuildKey::Annotation => "Annotation",
        BuildKey::Environment => "Environment",
        BuildKey::ContainersConfModule => "ContainersConfModule",
        BuildKey::GlobalArgs => "GlobalArgs",
        BuildKey::ServiceName => "ServiceName",
        BuildKey::Volume => "Volume",
    }
}

const fn image_key_name(key: ImageKey) -> &'static str {
    match key {
        ImageKey::Image => "Image",
        ImageKey::ImageTag => "ImageTag",
        ImageKey::ServiceName => "ServiceName",
        ImageKey::AllTags => "AllTags",
        ImageKey::Arch => "Arch",
        ImageKey::AuthFile => "AuthFile",
        ImageKey::CertDir => "CertDir",
        ImageKey::ContainersConfModule => "ContainersConfModule",
        ImageKey::Creds => "Creds",
        ImageKey::DecryptionKey => "DecryptionKey",
        ImageKey::GlobalArgs => "GlobalArgs",
        ImageKey::OS => "OS",
        ImageKey::PodmanArgs => "PodmanArgs",
        ImageKey::Policy => "Policy",
        ImageKey::Retry => "Retry",
        ImageKey::RetryDelay => "RetryDelay",
        ImageKey::TLSVerify => "TLSVerify",
        ImageKey::Variant => "Variant",
    }
}

const fn kube_key_name(key: KubeKey) -> &'static str {
    match key {
        KubeKey::AutoUpdate => "AutoUpdate",
        KubeKey::ConfigMap => "ConfigMap",
        KubeKey::ContainersConfModule => "ContainersConfModule",
        KubeKey::ExitCodePropagation => "ExitCodePropagation",
        KubeKey::GlobalArgs => "GlobalArgs",
        KubeKey::KubeDownForce => "KubeDownForce",
        KubeKey::LogDriver => "LogDriver",
        KubeKey::Network => "Network",
        KubeKey::PodmanArgs => "PodmanArgs",
        KubeKey::PublishPort => "PublishPort",
        KubeKey::ServiceName => "ServiceName",
        KubeKey::SetWorkingDirectory => "SetWorkingDirectory",
        KubeKey::UserNS => "UserNS",
        KubeKey::Yaml => "Yaml",
        KubeKey::LogOpt => "LogOpt",
        KubeKey::RemapGid => "RemapGid",
        KubeKey::RemapUid => "RemapUid",
        KubeKey::RemapUidSize => "RemapUidSize",
        KubeKey::RemapUsers => "RemapUsers",
    }
}

const fn artifact_key_name(key: ArtifactKey) -> &'static str {
    match key {
        ArtifactKey::Artifact => "Artifact",
        ArtifactKey::AuthFile => "AuthFile",
        ArtifactKey::CertDir => "CertDir",
        ArtifactKey::Creds => "Creds",
        ArtifactKey::DecryptionKey => "DecryptionKey",
        ArtifactKey::Quiet => "Quiet",
        ArtifactKey::Retry => "Retry",
        ArtifactKey::RetryDelay => "RetryDelay",
        ArtifactKey::ServiceName => "ServiceName",
        ArtifactKey::TLSVerify => "TLSVerify",
        ArtifactKey::ContainersConfModule => "ContainersConfModule",
        ArtifactKey::GlobalArgs => "GlobalArgs",
        ArtifactKey::PodmanArgs => "PodmanArgs",
    }
}

const fn quadlet_key_name(key: QuadletKey) -> &'static str {
    match key {
        QuadletKey::DefaultDependencies => "DefaultDependencies",
    }
}

const fn pod_key_name(key: PodKey) -> &'static str {
    match key {
        PodKey::AddHost => "AddHost",
        PodKey::PodName => "PodName",
        PodKey::PublishPort => "PublishPort",
        PodKey::Network => "Network",
        PodKey::Volume => "Volume",
        PodKey::UserNS => "UserNS",
        PodKey::ShmSize => "ShmSize",
        PodKey::ExitPolicy => "ExitPolicy",
        PodKey::StopTimeout => "StopTimeout",
        PodKey::ServiceName => "ServiceName",
        PodKey::ContainersConfModule => "ContainersConfModule",
        PodKey::DNS => "DNS",
        PodKey::DNSOption => "DNSOption",
        PodKey::DNSSearch => "DNSSearch",
        PodKey::GIDMap => "GIDMap",
        PodKey::GlobalArgs => "GlobalArgs",
        PodKey::HostName => "HostName",
        PodKey::IP => "IP",
        PodKey::IP6 => "IP6",
        PodKey::Label => "Label",
        PodKey::NetworkAlias => "NetworkAlias",
        PodKey::PodmanArgs => "PodmanArgs",
        PodKey::SubGIDMap => "SubGIDMap",
        PodKey::SubUIDMap => "SubUIDMap",
        PodKey::UIDMap => "UIDMap",
    }
}

const fn network_key_name(key: NetworkKey) -> &'static str {
    match key {
        NetworkKey::NetworkName => "NetworkName",
        NetworkKey::Driver => "Driver",
        NetworkKey::Options => "Options",
        NetworkKey::Internal => "Internal",
        NetworkKey::IPv6 => "IPv6",
        NetworkKey::IPAMDriver => "IPAMDriver",
        NetworkKey::Subnet => "Subnet",
        NetworkKey::Gateway => "Gateway",
        NetworkKey::IPRange => "IPRange",
        NetworkKey::Label => "Label",
        NetworkKey::ContainersConfModule => "ContainersConfModule",
        NetworkKey::DisableDNS => "DisableDNS",
        NetworkKey::DNS => "DNS",
        NetworkKey::GlobalArgs => "GlobalArgs",
        NetworkKey::InterfaceName => "InterfaceName",
        NetworkKey::NetworkDeleteOnStop => "NetworkDeleteOnStop",
        NetworkKey::PodmanArgs => "PodmanArgs",
        NetworkKey::ServiceName => "ServiceName",
    }
}

const fn volume_key_name(key: VolumeKey) -> &'static str {
    match key {
        VolumeKey::VolumeName => "VolumeName",
        VolumeKey::Driver => "Driver",
        VolumeKey::Options => "Options",
        VolumeKey::Label => "Label",
        VolumeKey::Device => "Device",
        VolumeKey::Type => "Type",
        VolumeKey::Copy => "Copy",
        VolumeKey::ContainersConfModule => "ContainersConfModule",
        VolumeKey::GlobalArgs => "GlobalArgs",
        VolumeKey::PodmanArgs => "PodmanArgs",
        VolumeKey::User => "User",
        VolumeKey::Group => "Group",
        VolumeKey::UID => "UID",
        VolumeKey::GID => "GID",
        VolumeKey::ServiceName => "ServiceName",
        VolumeKey::Image => "Image",
    }
}

const fn section_name(section: SectionKind) -> &'static str {
    match section {
        SectionKind::Unit => "Unit",
        SectionKind::Container => "Container",
        SectionKind::Pod => "Pod",
        SectionKind::Network => "Network",
        SectionKind::Volume => "Volume",
        SectionKind::Build => "Build",
        SectionKind::Image => "Image",
        SectionKind::Kube => "Kube",
        SectionKind::Artifact => "Artifact",
        SectionKind::Quadlet => "Quadlet",
        SectionKind::Service => "Service",
        SectionKind::Install => "Install",
        SectionKind::Unknown => "Unknown",
    }
}
