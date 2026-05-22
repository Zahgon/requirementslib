import collections
import copy
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from sysconfig import get_path
from typing import (
    Any,
    AnyStr,
    Dict,
    Generator,
    List,
    Optional,
    Sequence,
    Set,
    Text,
    Tuple,
    TypeVar,
    Union,
)
from urllib import parse as urllib_parse
from urllib.parse import SplitResult, unquote, urlparse
from urllib.request import url2pathname

from pip._internal.index.package_finder import PackageFinder
from pip._internal.models.link import Link
from pip._internal.models.wheel import Wheel
from pip._internal.req.constructors import (
    _strip_extras,
    install_req_from_editable,
    install_req_from_line,
)
from pip._internal.req.req_install import InstallRequirement
from pip._internal.utils.temp_dir import global_tempdir_manager
from pip._internal.utils.urls import path_to_url, url_to_path
from pip._vendor.distlib.util import cached_property
from pip._vendor.packaging.markers import Marker
from pip._vendor.packaging.requirements import Requirement as PackagingRequirement
from pip._vendor.packaging.specifiers import (
    InvalidSpecifier,
    LegacySpecifier,
    Specifier,
    SpecifierSet,
)
from pip._vendor.packaging.utils import canonicalize_name
from pip._vendor.packaging.version import parse
from pydantic import Field

from ..environment import MYPY_RUNNING
from ..exceptions import RequirementError
from ..fileutils import (
    create_tracked_tempdir,
    get_converted_relative_path,
    is_file_url,
    is_valid_url,
    normalize_path,
    temp_path,
)
from ..funktools import dedup
from ..utils import (
    VCS_LIST,
    add_ssh_scheme_to_git_uri,
    get_setup_paths,
    is_installable_dir,
    is_installable_file,
    is_vcs,
    strip_ssh_from_git_uri,
)
from .common import ReqLibBaseModel
from .markers import normalize_marker_str
from .setup_info import (
    SetupInfo,
    _prepare_wheel_building_kwargs,
    ast_parse_setup_py,
    get_metadata,
)
from .url import URI
from .utils import (
    DIRECT_URL_RE,
    HASH_STRING,
    build_vcs_uri,
    convert_direct_url_to_url,
    create_link,
    expand_env_variables,
    extras_to_string,
    format_requirement,
    get_default_pyproject_backend,
    get_pyproject,
    get_version,
    init_requirement,
    make_install_requirement,
    normalize_name,
    parse_extras_str,
    specs_to_string,
    split_markers_from_line,
    split_ref_from_uri,
    split_vcs_method_from_uri,
    validate_path,
    validate_vcs,
)
from .vcs import VCSRepository

if MYPY_RUNNING:
    S = TypeVar("S", bytes, str, Text)


SPECIFIERS_BY_LENGTH = sorted(list(Specifier._operators.keys()), key=len, reverse=True)


class Line(ReqLibBaseModel):
    line: str
    extras: Optional[Union[List[str], Set[str], Tuple[str, ...]]] = None
    editable: bool = False
    hashes: List[str] = []
    markers: Optional[str] = None
    vcs: Optional[str] = None
    path: Optional[str] = None
    relpath: Optional[str] = None
    uri: Optional[str] = None
    _link: Optional[Any] = None
    is_local: bool = False
    _name: Optional[str] = None
    _specifier: Optional[str] = None
    parsed_marker: Optional[Any] = None
    preferred_scheme: Optional[str] = None
    _requirement: Optional[Any] = None
    _parsed_url: Optional[Any] = None
    _setup_cfg: Optional[str] = None
    _setup_py: Optional[str] = None
    _pyproject_toml: Optional[str] = None
    _pyproject_requires: Optional[Tuple[str, ...]] = None
    _pyproject_backend: Optional[str] = None
    _wheel_kwargs: Optional[Dict[str, str]] = None
    _vcsrepo: Optional[Any] = None
    _stack: Optional[Any] = None
    setup_info: Optional[Any] = None
    _ref: Optional[str] = None
    _ireq: Optional[Any] = None
    _src_root: Optional[str] = None
    dist: Optional[Any] = None

    class Config:
        validate_assignment = True
        arbitrary_types_allowed = True
        allow_mutation = True
        include_private_attributes = True
        keep_untouched = (cached_property,)

    def __init__(
        self,
        line: str,
        extras: Optional[Union[List[str], Set[str], Tuple[str, ...]]] = None,
        name: Optional[str] = None,
        editable: Optional[bool] = False,
    ) -> None:
        super().__init__(line=line, extras=extras)
        if line.startswith("-e "):
            line = line[len("-e ") :]
            self.editable = True
        if extras is not None:
            self.extras = tuple(sorted(set(extras)))
        self.line = line
        self.parse()

    def __hash__(self):
        # Convert the _requirement attribute to a hashable type if it's a dict
        requirement_hash = (
            hash(tuple(self._requirement.items()))
            if isinstance(self._requirement, dict)
            else self._requirement
        )

        # Convert the extras attribute to a hashable type if it's a dict
        extras_hash = (
            hash(tuple(self.extras.items()))
            if isinstance(self.extras, dict)
            else tuple(self.extras)
        )

        return hash(
            (
                self.editable,
                self.line,
                self.markers,
                extras_hash,
                tuple(self.hashes),
                self.vcs,
                self.uri,
                self.path,
                self.name,
                requirement_hash,
            )
        )

    def __repr__(self):
        try:
            return (
                "<Line (editable={self.editable}, name={self._name}, path={self.path}, "
                "uri={self.uri}, extras={self.extras}, markers={self.markers}, vcs={self.vcs}"
                ", specifier={self._specifier}, pyproject={self._pyproject_toml}, "
                "pyproject_requires={self._pyproject_requires}, "
                "pyproject_backend={self._pyproject_backend}, ireq={self._ireq})>".format(
                    self=self
                )
            )
        except Exception:
            return "<Line {0}>".format(self.__dict__.values())

    def __str__(self) -> str:
        if self.markers:
            return "{0} ; {1}".format(self.get_line(), self.markers)
        return self.get_line()



    @classmethod
    def split_hashes(cls, line: str) -> Tuple[str, List[str]]:
        if "--hash" not in line:
            return line, []
        split_line = line.split()
        line_parts = []  # type: List[str]
        hashes = []  # type: List[str]
        for part in split_line:
            if part.startswith("--hash"):
                param, _, value = part.partition("=")
                hashes.append(value)
            else:
                line_parts.append(part)
        line = " ".join(line_parts)
        return line, hashes









    @property
    def specifiers(self) -> Optional[SpecifierSet]:
        ireq_needs_specifier = False
        req_needs_specifier = False
        if self.ireq is None or self.ireq.req is None or not self.ireq.req.specifier:
            ireq_needs_specifier = True
        if self.requirement is None or not self.requirement.specifier:
            req_needs_specifier = True
        if any([ireq_needs_specifier, req_needs_specifier]):
            # TODO: Should we include versions for VCS dependencies? IS there a reason not
            # to? For now we are using hashes as the equivalent to pin
            # note: we need versions for direct dependencies at the very least
            if (
                self.is_file
                or self.is_remote_url
                or self.is_path
                or (self.is_vcs and not self.editable)
            ):
                if self.specifier is not None:
                    specifier = self.specifier
                    if not isinstance(specifier, SpecifierSet):
                        specifier = SpecifierSet(specifier)
                    return specifier
        if self._ireq is not None and self._ireq.req is not None:
            return self._ireq.req.specifier
        elif self.requirement is not None:
            return self.requirement.specifier
        return None

    def set_specifiers(self, specifiers):
        if not isinstance(specifiers, SpecifierSet):
            if isinstance(specifiers, str):
                specifiers = SpecifierSet(specifiers)
            else:
                raise TypeError("Must pass a string or a SpecifierSet")
        specs = self.get_requirement_specs(specifiers)
        if self._ireq and self._ireq.req is not None:
            self._ireq.req.specifier = specifiers
            self._ireq.req.specs = specs
        if self.requirement is not None:
            self.requirement.specifier = specifiers
            self.requirement.specs = specs

    @classmethod
    def get_requirement_specs(cls, specifierset):
        # type: (SpecifierSet) -> List[Tuple[AnyStr, AnyStr]]
        specs = []
        spec = next(iter(specifierset._specs), None)
        if spec:
            specs.append(spec._spec)
        return specs


    def populate_setup_paths(self) -> None:
        if not self.link and not self.path:
            self.parse_link()
        if not self.path:
            return
        base_path = self.base_path
        if base_path is None:
            return
        setup_paths = get_setup_paths(base_path, subdirectory=self.subdirectory)
        self._setup_py = setup_paths.get("setup_py")
        self._setup_cfg = setup_paths.get("setup_cfg")
        self._pyproject_toml = setup_paths.get("pyproject_toml")

    def get_setup_paths(self) -> None:
        if not self.link and not self.path:
            self.parse_link()
        base_path = self.base_path
        if base_path is None:
            return
        setup_paths = get_setup_paths(base_path, subdirectory=self.subdirectory)
        self._setup_py = setup_paths.get("setup_py")
        self._setup_cfg = setup_paths.get("setup_cfg")
        self._pyproject_toml = setup_paths.get("pyproject_toml")



    def parse_hashes(self):
        # type: () -> "Line"
        """Parse hashes from *self.line* and set them on the current object.

        :returns: Self
        :rtype: `:class:~Line`
        """
        line, hashes = self.split_hashes(self.line)
        self.hashes = hashes
        self.line = line
        return self

    def parse_extras(self):
        # type: () -> "Line"
        """
        Parse extras from *self.line* and set them on the current object
        :returns: self
        :rtype: :class:`~Line`
        """
        extras = None
        line = "{0}".format(self.line)
        if any([self.is_vcs, self.is_url, "@" in line]):
            try:
                if self.parsed_url.name:
                    self._name = self.parsed_url.name
                if (
                    self.parsed_url.host
                    and self.parsed_url.path
                    and self.parsed_url.scheme
                ):
                    self.line = self.parsed_url.to_string(
                        escape_password=False,
                        direct=False,
                        strip_ssh=self.parsed_url.is_implicit_ssh,
                    )
            except ValueError:
                self.line, extras = _strip_extras(self.line)
        else:
            self.line, extras = _strip_extras(self.line)
        extras_set = set()  # type: Set[str]
        if extras is not None:
            extras_set = set(parse_extras_str(extras))
        if self._name:
            self._name, name_extras = _strip_extras(self._name)
            if name_extras:
                name_extras = set(parse_extras_str(name_extras))
                extras_set |= name_extras
        if extras_set is not None:
            self.extras = tuple(sorted(extras_set))
        return self

    def get_url(self):
        # type: () -> str
        """Sets ``self.name`` if given a **PEP-508** style URL."""
        return self.parsed_url.to_string(
            escape_password=False, direct=False, strip_ref=True
        )








    @property
    def is_vcs(self):
        # type: () -> bool
        # Installable local files and installable non-vcs urls are handled
        # as files, generally speaking
        try:
            if is_vcs(self.line) or is_vcs(self.get_url()):
                return True
        except ValueError:
            return False
        return False




    @property
    def is_file_url(self):
        # type: () -> bool
        try:
            url = self.get_url()
        except ValueError:
            return False
        try:
            parsed_url_scheme = self.parsed_url.scheme
        except ValueError:
            return False
        if url and is_file_url(url) or parsed_url_scheme == "file":
            return True
        return False

    @property
    def is_file(self):
        # type: () -> bool
        try:
            url = self.get_url()
        except ValueError:
            return False
        if (
            self.is_path
            or (is_file_url(url) and is_installable_file(url))
            or (
                self._parsed_url
                and self._parsed_url.is_file_url
                and is_installable_file(self._parsed_url.url_without_fragment_or_ref)
            )
        ):
            return True
        return False






    def get_setup_info(self) -> SetupInfo:
        setup_info = self.setup_info
        if setup_info is None:
            with global_tempdir_manager():
                setup_info = SetupInfo.from_ireq(self.ireq, subdir=self.subdirectory)
                if not setup_info.name:
                    setup_info.get_info()
        return setup_info

    def set_setup_info(self, setup_info) -> None:
        self.setup_info = setup_info
        if setup_info.version:
            self.set_specifiers(f"=={setup_info.version}")
        if setup_info.name and not self.name:
            self.name = setup_info.name











    def _parse_wheel(self):
        # type: () -> Optional[str]
        if not self.is_wheel:
            return
        _wheel = Wheel(self.link.filename)
        name = _wheel.name
        version = _wheel.version
        self._specifier = "=={0}".format(version)
        return name

    def _parse_name_from_link(self):
        # type: () -> Optional[str]
        if self.link is None:
            return None
        if getattr(self.link, "egg_fragment", None):
            return self.link.egg_fragment
        elif self.is_wheel:
            return self._parse_wheel()
        return None

    def _parse_name_from_line(self) -> Optional[str]:
        if not self.is_named:
            pass
        try:
            self._requirement = init_requirement(self.line)
        except Exception:
            raise RequirementError(
                "Failed parsing requirement from {0!r}".format(self.line)
            )
        name = self._requirement.name
        if not self._specifier and self._requirement and self._requirement.specifier:
            self._specifier = specs_to_string(self._requirement.specifier)
        if self._requirement.extras and not self.extras:
            self.extras = self._requirement.extras
        if not name:
            name = self.line
            specifier_match = next(
                iter(spec for spec in SPECIFIERS_BY_LENGTH if spec in self.line), None
            )
            specifier = None  # type: Optional[str]
            if specifier_match:
                specifier = "{0!s}".format(specifier_match)
            if specifier is not None and specifier in name:
                name, specifier, version = name.partition(specifier)
                self._specifier = "{0}{1}".format(specifier, version)
        return name

    def _parse_name_from_path(self):
        # type: () -> Optional[S]
        path = self.path
        if path and path.startswith("file:"):
            parsed_url = urlparse(path)
            path = url2pathname(parsed_url.path)
        if path and self.is_local and is_installable_dir(path):
            metadata = get_metadata(path)
            if metadata:
                name = metadata.get("name", "")
                if name and name != "wheel":
                    return name
            parsed_setup_cfg = self.parsed_setup_cfg
            if parsed_setup_cfg:
                name = parsed_setup_cfg.get("name", "")
                if name:
                    return name

            parsed_setup_py = self.parsed_setup_py
            if parsed_setup_py:
                name = parsed_setup_py.get("name", "")
                if name and isinstance(name, str):
                    return name
        return None

    def parse_name(self) -> None:
        name = None
        if self.link is not None and self.line_is_installable:
            name = self._parse_name_from_link()
        if name is None and (
            (self.is_remote_url or self.is_artifact or self.is_vcs) and self.parsed_url
        ):
            if self._parsed_url.fragment:
                _, _, name = self._parsed_url.fragment.partition("egg=")
                if "&" in name:
                    # subdirectory fragments might also be in here
                    name, _, _ = name.partition("&")
        if name is None and self.is_named:
            name = self._parse_name_from_line()
        elif name is None and (self.is_file or self.is_remote_url or self.is_path):
            if self.is_local:
                name = self._parse_name_from_path()
        if name is not None:
            name, extras = _strip_extras(name)
            if extras is not None and not self.extras:
                self.extras = tuple(sorted(set(parse_extras_str(extras))))
        self._name = name



    def parse_link(self):
        # type: () -> "Line"
        parsed_url = None  # type: Optional[URI]
        if (
            not is_valid_url(self.line)
            and is_installable_file(os.path.abspath(self.line))
            and (
                self.line.startswith("./")
                or (os.path.exists(self.line) or os.path.isabs(self.line))
            )
        ):
            url = path_to_url(os.path.abspath(self.line))
            self._parsed_url = parsed_url = URI.parse(url)
        elif any(
            [
                is_valid_url(self.line),
                is_vcs(self.line),
                is_file_url(self.line),
                self.is_direct_url,
            ]
        ):
            parsed_url = self.parsed_url
        if parsed_url is None or (
            parsed_url.is_file_url and not parsed_url.is_installable
        ):
            return None
        if parsed_url.is_vcs:
            self.vcs, _ = parsed_url.scheme.split("+")
        if parsed_url.is_file_url:
            self.is_local = True
        parsed_link = parsed_url.as_link
        self._ref = parsed_url.ref
        self.uri = parsed_url.bare_url
        if parsed_url.name:
            self._name = parsed_url.name
        if parsed_url.extras:
            self.extras = tuple(sorted(set(parsed_url.extras)))
        self._link = parsed_link
        vcs, prefer, relpath, path, uri, link = FileRequirement.get_link_from_line(
            self.line
        )
        ref = None
        if link is not None and "@" in unquote(link.path) and uri is not None:
            uri, _, ref = unquote(uri).rpartition("@")
        if relpath is not None and "@" in relpath:
            relpath, _, ref = relpath.rpartition("@")
        if path is not None and "@" in path:
            path, prefix = split_ref_from_uri(path)
        link_url = link.url_without_fragment
        if "@" in link_url:
            link_url, _ = split_ref_from_uri(link_url)
        self.preferred_scheme = prefer
        self.relpath = relpath
        self.path = path
        self.uri = uri
        if prefer in ("path", "relpath") or uri.startswith("file"):
            self.is_local = True
            if uri.startswith("file"):
                self.path = uri
        if parsed_url.is_vcs or parsed_url.is_direct_url and parsed_link:
            self._link = parsed_link
        else:
            self._link = link
        return self

    def parse_markers(self):
        # type: () -> None
        if self.markers:
            pkg_name, markers = split_markers_from_line(self.line)
            self.parsed_marker = markers

    @property
    def requirement_info(self):
        # type: () -> Tuple[Optional[S], Tuple[Optional[S], ...], Optional[S]]
        """
        Generates a 3-tuple of the requisite *name*, *extras* and *url* to generate a
        :class:`~packaging.requirements.Requirement` out of.
        :return: A Tuple of an optional name, a Tuple of extras, and an optional URL.
        :rtype: Tuple[Optional[S], Tuple[Optional[S], ...], Optional[S]]
        """
        pass

    @property
    def line_is_installable(self):
        # type: () -> bool
        """This is a safeguard against decoy requirements when a user installs
        a package whose name coincides with the name of a folder in the cwd,
        e.g. install *alembic* when there is a folder called *alembic* in the
        working directory.

        In this case we first need to check that the given requirement
        is a valid URL, VCS requirement, or installable filesystem path
        before deciding to treat it as a file requirement over a named
        requirement.
        """
        pass

    def parse(self):
        # type: () -> None
        self.line = self.line.strip()
        if self.line.startswith('"'):
            self.line = self.line.strip('"')
        self.line, self.markers = split_markers_from_line(self.parse_hashes().line)
        if self.markers:
            self.markers = self.markers.replace('"', "'")
        self.parse_extras()
        if self.line.startswith("git+file:/") and not self.line.startswith(
            "git+file:///"
        ):
            self.line = self.line.replace("git+file:/", "git+file:///")
        self.parse_markers()
        if self.is_file_url:
            if self.line_is_installable:
                self.populate_setup_paths()
            else:
                raise RequirementError(
                    "Supplied requirement is not installable: {0!r}".format(self.line)
                )
        elif self.is_named and self._name is None:
            self.parse_name()
        self.parse_link()


class NamedRequirement(ReqLibBaseModel):
    name: str
    version: Optional[str]
    req: PackagingRequirement
    extras: Optional[Tuple[str, ...]] = Field(default_factory=list)
    editable: bool = False
    parsed_line: Optional[Line] = None

    class Config:
        validate_assignment = True
        arbitrary_types_allowed = True
        allow_mutation = True
        include_private_attributes = True
        keep_untouched = (cached_property,)

    def __init__(self, **data):
        super().__init__(**data)

        self.parsed_line = Line(line=self.line_part)

        # Set default values using the methods
        if not self.req:
            self.req = self.get_requirement()

    @classmethod
    def from_line(cls, line, parsed_line=None) -> "NamedRequirement":
        req = init_requirement(line)
        specifiers = None  # type: Optional[str]
        if req.specifier:
            specifiers = specs_to_string(req.specifier)
        req.line = line
        name = getattr(req, "name", None)
        if not name:
            name = getattr(req, "project_name", None)
            req.name = name
        if not name:
            name = getattr(req, "key", line)
            req.name = name
        creation_kwargs = {
            "name": name,
            "version": specifiers,
            "req": req,
            "parsed_line": parsed_line,
            "extras": None,
        }
        extras = None  # type: Optional[Tuple[str, ...]]
        if req.extras:
            extras = tuple(req.extras)
        creation_kwargs["extras"] = extras
        return cls(**creation_kwargs)

    @classmethod
    def from_pipfile(cls, name: str, pipfile: Dict[str, Any]) -> "NamedRequirement":
        creation_args = {}
        if hasattr(pipfile, "keys"):
            # Get field names from the Pydantic model
            pydantic_fields = cls.__fields__.keys()
            creation_args = {k: v for k, v in pipfile.items() if k in pydantic_fields}
        creation_args["name"] = name
        version = get_version(pipfile)
        extras = creation_args.get("extras", None)
        creation_args["version"] = version
        req = init_requirement("{0}{1}".format(name, version))
        if req and extras and req.extras and isinstance(req.extras, tuple):
            if isinstance(extras, str):
                req.extras = (extras,) + tuple(
                    ["{0}".format(xtra) for xtra in req.extras]
                )
            elif isinstance(extras, (tuple, list)):
                req.extras += tuple(extras)
        creation_args["req"] = req
        return cls(**creation_args)




LinkInfo = collections.namedtuple(
    "LinkInfo", ["vcs_type", "prefer", "relpath", "path", "uri", "link"]
)


class FileRequirement(ReqLibBaseModel):
    """File requirements for tar.gz installable files or wheels or setup.py
    containing directories."""

    setup_path: Optional[str] = None
    path: Optional[str] = None
    editable: bool = False
    extras: Optional[Tuple[str, ...]] = ()
    uri_scheme: Optional[str] = None
    uri: Optional[str] = Field(default_factory=lambda: "")
    name: Optional[str] = Field(default_factory=lambda: "")
    link: Optional[Link] = Field(default_factory=lambda: None)
    pyproject_requires: Optional[Tuple[str, ...]] = ()
    pyproject_backend: Optional[str] = None
    pyproject_path: Optional[Any] = None
    subdirectory: Optional[str] = None
    setup_info: Optional[SetupInfo] = None
    _has_hashed_name: bool = False
    parsed_line: Optional[Line] = None
    req: Optional[PackagingRequirement] = Field(default_factory=lambda: None)

    class Config:
        validate_assignment = True
        arbitrary_types_allowed = True
        allow_mutation = True
        include_private_attributes = True
        keep_untouched = (cached_property,)

    def __init__(self, **data):
        super().__init__(**data)
        # Set default values using the methods
        if not self.name:
            self.name = self.get_name()
        if not self.link:
            self.link = self.get_link()
        if not self.req:
            self.req = self.get_requirement()
        if not self.uri:
            self.uri = self.get_uri()
        if not self.path and self.uri:
            self.path = self.uri
            self.uri_scheme = "file"
        elif self.path and self.path.startswith("file:"):
            self.uri_scheme = "file"
        elif self.path:
            self.uri_scheme = "path"
        # self.parse_setup_info()
        if self.parsed_line is None:
            self.parsed_line = Line(line=self.line_part)
        if self.name is None and self.parsed_line:
            if self.parsed_line.setup_info:
                self.setup_info = self.parsed_line.setup_info
                if self.parsed_line.setup_info.name:
                    self.name = self.parsed_line.setup_info.name
        if self.req is None and (
            self.parsed_line is not None and self.parsed_line.requirement is not None
        ):
            self.req = self.parsed_line.requirement
        if self.parsed_line and self.parsed_line.ireq and not self.parsed_line.ireq.req:
            if self.req is not None and self.parsed_line._ireq is not None:
                self.parsed_line._ireq.req = self.req

    @classmethod
    def get_link_from_line(cls, line):
        # type: (str) -> LinkInfo
        """Parse link information from given requirement line. Return a
        6-tuple:

        - `vcs_type` indicates the VCS to use (e.g. "git"), or None.
        - `prefer` is either "file", "path" or "uri", indicating how the
            information should be used in later stages.
        - `relpath` is the relative path to use when recording the dependency,
            instead of the absolute path/URI used to perform installation.
            This can be None (to prefer the absolute path or URI).
        - `path` is the absolute file path to the package. This will always use
            forward slashes. Can be None if the line is a remote URI.
        - `uri` is the absolute URI to the package. Can be None if the line is
            not a URI.
        - `link` is an instance of :class:`pipenv.patched.pip._internal.index.Link`,
            representing a URI parse result based on the value of `uri`.
        This function is provided to deal with edge cases concerning URIs
        without a valid netloc. Those URIs are problematic to a straight
        ``urlsplit` call because they cannot be reliably reconstructed with
        ``urlunsplit`` due to a bug in the standard library:
        >>> from urllib.parse import urlsplit, urlunsplit
        >>> urlunsplit(urlsplit('git+file:///this/breaks'))
        'git+file:/this/breaks'
        >>> urlunsplit(urlsplit('file:///this/works'))
        'file:///this/works'
        See `https://bugs.python.org/issue23505#msg277350`.
        """

        # Git allows `git@github.com...` lines that are not really URIs.
        # Add "ssh://" so we can parse correctly, and restore afterward.
        fixed_line = add_ssh_scheme_to_git_uri(line)  # type: str
        added_ssh_scheme = fixed_line != line  # type: bool

        # We can assume a lot of things if this is a local filesystem path.
        if "://" not in fixed_line:
            p = Path(fixed_line).absolute()  # type: Path
            path = p.as_posix()  # type: Optional[str]
            uri = p.as_uri()  # type: str
            link = create_link(uri)  # type: Link
            relpath = None  # type: Optional[str]
            try:
                relpath = get_converted_relative_path(path)
            except ValueError:
                relpath = None
            return LinkInfo(None, "path", relpath, path, uri, link)

        # This is an URI. We'll need to perform some elaborated parsing.

        parsed_url = urllib_parse.urlsplit(fixed_line)  # type: SplitResult
        original_url = parsed_url._replace()  # type: SplitResult

        # Split the VCS part out if needed.
        original_scheme = parsed_url.scheme  # type: str
        vcs_type = None  # type: Optional[str]
        if "+" in original_scheme:
            scheme = None  # type: Optional[str]
            vcs_type, _, scheme = original_scheme.partition("+")
            parsed_url = parsed_url._replace(scheme=scheme)  # type: ignore
            prefer = "uri"  # type: str
        else:
            vcs_type = None
            prefer = "file"

        if parsed_url.scheme == "file" and parsed_url.path:
            # This is a "file://" URI. Use url_to_path and path_to_url to
            # ensure the path is absolute. Also we need to build relpath.
            path = Path(url_to_path(urllib_parse.urlunsplit(parsed_url))).as_posix()
            try:
                relpath = get_converted_relative_path(path)
            except ValueError:
                relpath = None
            uri = path_to_url(path)
        else:
            # This is a remote URI. Simply use it.
            path = None
            relpath = None
            # Cut the fragment, but otherwise this is fixed_line.
            uri = urllib_parse.urlunsplit(
                parsed_url._replace(scheme=original_scheme, fragment="")  # type: ignore
            )

        if added_ssh_scheme:
            original_uri = urllib_parse.urlunsplit(
                original_url._replace(scheme=original_scheme, fragment="")  # type: ignore
            )
            uri = strip_ssh_from_git_uri(original_uri)

        # Re-attach VCS prefix to build a Link.
        link = create_link(
            urllib_parse.urlunsplit(
                parsed_url._replace(scheme=original_scheme)
            )  # type: ignore
        )

        return LinkInfo(vcs_type, prefer, relpath, path, uri, link)



    def parse_setup_info(self) -> Optional[SetupInfo]:
        if self.setup_info is None and self.parsed_line:
            if self.parsed_line and self.parsed_line and self.parsed_line.setup_info:
                if self.parsed_line.setup_info and not self.parsed_line.setup_info.name:
                    with global_tempdir_manager():
                        self.parsed_line.setup_info.get_info()
                self.setup_info = self.parsed_line.setup_info
            elif self.parsed_line and (
                self.parsed_line.ireq and not self.parsed_line.is_wheel
            ):
                with global_tempdir_manager():
                    self.setup_info = SetupInfo.from_ireq(
                        self.parsed_line.ireq, subdir=self.subdirectory
                    )
            else:
                if self.link and not self.link.is_wheel:
                    self.setup_info = Line(self.line_part).setup_info
                    with global_tempdir_manager():
                        self.setup_info.get_info()
        return self.setup_info

    def set_setup_info(self, setup_info) -> None:
        self.setup_info = setup_info
        if self.parsed_line:
            self.parsed_line.setup_info = setup_info









    @classmethod
    def from_line(
        cls, line, editable=None, extras=None, parsed_line=None
    ) -> Union["FileRequirement", "VCSRequirement"]:
        parsed_line = Line(line=line)
        file_req_from_parsed_line(parsed_line)

    @classmethod
    def from_pipfile(cls, name, pipfile) -> Union["FileRequirement", "VCSRequirement"]:
        # Parse the values out. After this dance we should have two variables:
        # path - Local filesystem path.
        # uri - Absolute URI that is parsable with urlsplit.
        # One of these will be a string; the other would be None.
        uri = pipfile.get("uri")
        fil = pipfile.get("file")
        path = pipfile.get("path")
        if path and isinstance(path, str):
            if not urllib_parse.urlparse(path).scheme and not os.path.isabs(path):
                path = get_converted_relative_path(path)
        if path and uri:
            raise ValueError("do not specify both 'path' and 'uri'")
        uri = uri or fil or path

        # Decide that scheme to use.
        # 'file' - A file:// URI (possibly with VCS prefix).
        # 'path' - local filesystem path.
        # 'uri' - Any other URI.
        if fil or (path and path.startswith("file:/")):
            uri_scheme = "file"
        else:
            uri_scheme = "path"

        if not uri:
            uri = path_to_url(path)
        link_info = None  # type: Optional[LinkInfo]
        if uri and isinstance(uri, str):
            link_info = cls.get_link_from_line(uri)
        else:
            raise ValueError(
                "Failed parsing requirement from pipfile: {0!r}".format(pipfile)
            )
        link = None  # type: Optional[Link]
        if link_info:
            link = link_info.link
            if link.url_without_fragment:
                uri = link.url_without_fragment
        extras = ()  # type: Optional[Tuple[str, ...]]
        if "extras" in pipfile:
            extras = tuple(pipfile["extras"])  # type: ignore
        editable = pipfile["editable"] if "editable" in pipfile else False
        arg_dict = {
            "name": name,
            "path": path,
            "uri": uri,
            "editable": editable,
            "link": link,
            "uri_scheme": uri_scheme,
            "extras": extras if extras else None,
        }

        extras_string = "" if not extras else extras_to_string(extras)
        if editable and uri_scheme == "path":
            line = "{0}{1}".format(path, extras_string)
        else:
            if name:
                line_name = "{0}{1}".format(name, extras_string)
                line = "{0}#egg={1}".format(link.url_without_fragment, line_name)
            else:
                if link:
                    line = link.url
                elif uri and isinstance(uri, str):
                    line = uri
                else:
                    raise ValueError(
                        "Failed parsing requirement from pipfile: {0!r}".format(pipfile)
                    )
                line = "{0}{1}".format(line, extras_string)
            if "subdirectory" in pipfile:
                arg_dict["subdirectory"] = pipfile["subdirectory"]
                line = "{0}&subdirectory={1}".format(line, pipfile["subdirectory"])
        if editable:
            line = "-e {0}".format(line)
        arg_dict["parsed_line"] = Line(line=line, extras=extras)
        arg_dict["setup_info"] = arg_dict["parsed_line"].setup_info
        return cls(**arg_dict)  # type: ignore




class VCSRequirement(FileRequirement):
    editable: Optional[bool] = None
    uri: Optional[str] = None
    path: Optional[str] = Field(default=None, validator=validate_path)
    vcs: Optional[str] = Field(default=None, validator=validate_vcs)
    ref: Optional[str] = None
    _repo: Optional[VCSRepository] = None
    _base_line: Optional[str] = None
    parsed_line: Optional[Line] = None
    uri_scheme: Optional[str] = None
    name: str
    link: Optional[Link]
    req: Optional[PackagingRequirement]

    def __init__(self, **data):
        super().__init__(**data)
        if not self.uri and self.path:
            self.uri = path_to_url(self.path)
        if self.uri is not None:
            split = urllib_parse.urlsplit(self.uri)
            scheme, rest = split[0], split[1:]
            vcs_type = ""
            if "+" in scheme:
                vcs_type, scheme = scheme.split("+", 1)
                vcs_type = "{0}+".format(vcs_type)
            new_uri = urllib_parse.urlunsplit((scheme,) + rest[:-1] + ("",))
            new_uri = "{0}{1}".format(vcs_type, new_uri)
            self.uri = new_uri












    @classmethod
    def from_pipfile(cls, name, pipfile) -> Union["FileRequirement", "VCSRequirement"]:
        creation_args = {}
        pipfile_keys = [
            k
            for k in (
                "ref",
                "vcs",
                "subdirectory",
                "path",
                "editable",
                "file",
                "uri",
                "extras",
            )
            + VCS_LIST
            if k in pipfile
        ]
        for key in pipfile_keys:
            if key == "extras" and key in pipfile:
                extras = pipfile[key]
                if isinstance(extras, (list, tuple)):
                    pipfile[key] = tuple(sorted({extra.lower() for extra in extras}))
                else:
                    pipfile[key] = extras
            if key in VCS_LIST and key in pipfile_keys:
                creation_args["vcs"] = key
                target = pipfile[key]
                if isinstance(target, str):
                    drive, path = os.path.splitdrive(target)
                    if (
                        not drive
                        and not os.path.exists(target)
                        and (
                            is_valid_url(target)
                            or is_file_url(target)
                            or target.startswith("git@")
                        )
                    ):
                        creation_args["uri"] = target
                    else:
                        creation_args["path"] = target
                        if os.path.isabs(target):
                            creation_args["uri"] = path_to_url(target)
            elif key in pipfile_keys:
                creation_args[key] = pipfile[key]
        creation_args["name"] = name
        cls_inst = cls(**creation_args)  # type: ignore
        return cls_inst

    @classmethod
    def from_line(
        cls, line, editable=None, extras=None, parsed_line=None
    ) -> Union["FileRequirement", "VCSRequirement"]:
        parsed_line = Line(line=line)
        return vcs_req_from_parsed_line(parsed_line)

    @property
    def line_part(self) -> str:
        """requirements.txt compatible line part sans-extras."""
        pass




class Requirement(ReqLibBaseModel):
    vcs: Optional[str] = Field(None, eq=True, order=True)
    req: Optional[Any] = Field(None, eq=True, order=True)
    markers: Optional[str] = Field("", eq=True, order=True)
    index: Optional[str] = Field(None, eq=True, order=True)
    editable: Optional[bool] = Field(None, eq=True, order=True)
    hashes: Set[str] = set()
    extras: Tuple[str, ...] = Field(tuple(), eq=True, order=True)
    _line_instance: Optional[Line] = None
    # ireq: Optional[InstallRequirement] = Field(None, eq=False, order=False)
    # _ireq: Optional[Any] = Field(None, eq=False, order=False)

    class Config:
        validate_assignment = True
        arbitrary_types_allowed = True
        allow_mutation = True
        include_private_attributes = True
        keep_untouched = (cached_property,)

    def __hash__(self):
        return hash(self.as_line())












    @cached_property
    def specifiers(self) -> Optional[str]:
        specs = self.get_specifiers
        if specs:
            return specs
        elif self.req and isinstance(self.req, NamedRequirement) and self.req.version:
            return "=={0}".format(self.req.version)
        elif (
            self.req
            and hasattr(self.req, "setup_info")
            and self.req.setup_info
            and self.req.setup_info.version
        ):
            return "=={0}".format(self.req.setup_info.version)
        # TODO This creates circular call chain that eventuallys gets cached by cached_property
        elif self.is_file_or_url or self.is_vcs:
            version, fetched = self.get_version_from_setup_info()
            if version is not None:
                return "=={0}".format(version)
            elif not fetched:
                try:
                    setupinfo_dict = self.run_requires()
                except Exception:
                    setupinfo_dict = None
                if setupinfo_dict is not None:
                    return "=={0}".format(setupinfo_dict.get("version"))
        elif self.req and hasattr(self.req, "setup_info") and self.req.setup_info.version:
            return "=={0}".format(self.req.setup_info.version)

    @cached_property
    def is_vcs(self) -> bool:
        return isinstance(self.req, VCSRequirement)






    @classmethod
    def from_line(cls, line, parse_setup_info=True) -> "Requirement":
        if isinstance(line, Requirement):
            return line
        if isinstance(line, InstallRequirement):
            line = format_requirement(line)
        parsed_line = Line(line=line)
        if parse_setup_info and not parsed_line.is_named and not parsed_line.is_wheel:
            parsed_line.set_setup_info(parsed_line.get_setup_info())
        if (
            (parsed_line.is_file and parsed_line.is_installable)
            or parsed_line.is_remote_url
        ) and not parsed_line.is_vcs:
            r = file_req_from_parsed_line(parsed_line)
        elif parsed_line.is_vcs:
            r = vcs_req_from_parsed_line(parsed_line)
        elif line == "." and not is_installable_file(line):
            raise RequirementError(
                "Error parsing requirement %s -- are you sure it is installable?" % line
            )
        else:
            r = named_req_from_parsed_line(parsed_line)
        req_markers = None
        if parsed_line.markers:
            req_markers = PackagingRequirement(
                "fakepkg ; {0}".format(parsed_line.markers)
            )
        if r is not None and r.req is not None:
            r.req.marker = getattr(req_markers, "marker", None) if req_markers else None
        args = {
            "name": r.name,
            "vcs": parsed_line.vcs,
            "req": r,
            "markers": parsed_line.markers,
            "editable": parsed_line.editable,
        }
        if parsed_line.extras:
            extras = tuple(sorted(dedup([extra.lower() for extra in parsed_line.extras])))
            args["extras"] = extras
            if r is not None:
                r.extras = extras
            elif r is not None and r.extras is not None:
                args["extras"] = tuple(
                    sorted(dedup([extra.lower() for extra in r.extras]))
                )  # type: ignore
            if r.req is not None:
                r.req.extras = args["extras"]
        if parsed_line.hashes:
            args["hashes"] = tuple(parsed_line.hashes)  # type: ignore
        cls_inst = cls(**args)  # type: ignore
        return cls_inst

    @classmethod
    def from_ireq(cls, ireq):
        return cls.from_line(format_requirement(ireq))


    @classmethod
    def from_pipfile(cls, name, pipfile):
        from .markers import PipenvMarkers

        _pipfile = {}
        if hasattr(pipfile, "keys"):
            _pipfile = dict(pipfile).copy()
        _pipfile["version"] = get_version(pipfile)
        vcs = next(iter([vcs for vcs in VCS_LIST if vcs in _pipfile]), None)
        if vcs:
            _pipfile["vcs"] = vcs
            r = VCSRequirement.from_pipfile(name, pipfile)
        elif any(key in _pipfile for key in ["path", "file", "uri"]):
            r = FileRequirement.from_pipfile(name, pipfile)
        else:
            r = NamedRequirement.from_pipfile(name, pipfile)
        markers = PipenvMarkers.from_pipfile(name, _pipfile)
        req_markers = None
        if markers:
            markers = str(markers)
            req_markers = PackagingRequirement("fakepkg ; {0}".format(markers))
            if r.req is not None:
                r.req.marker = req_markers.marker
        extras = _pipfile.get("extras")
        if r.req:
            r.req.specifier = SpecifierSet(_pipfile["version"])
            r.req.extras = (
                tuple(sorted(dedup([extra.lower() for extra in extras])))
                if extras
                else ()
            )
        args = {
            "name": r.name,
            "vcs": vcs,
            "req": r,
            "markers": markers,
            "extras": tuple(_pipfile.get("extras", ())),
            "editable": _pipfile.get("editable", False),
            "index": _pipfile.get("index"),
        }
        if any(key in _pipfile for key in ["hash", "hashes"]):
            args["hashes"] = _pipfile.get("hashes", [pipfile.get("hash")])
        cls_inst = cls(**args)
        return cls_inst

    def as_line(
        self,
        sources=None,
        include_hashes=True,
        include_extras=True,
        include_markers=True,
        as_list=False,
    ):
        """Format this requirement as a line in requirements.txt.

        If ``sources`` provided, it should be an sequence of mappings, containing
        all possible sources to be used for this requirement.

        If ``sources`` is omitted or falsy, no index information will be included
        in the requirement line.
        """
        pass



    @cached_property
    def get_version(self):
        return parse(self.get_specifier.version)








    def get_version_from_setup_info(self) -> Tuple[Optional[str], bool]:
        if self.req and isinstance(self.req, FileRequirement):
            self.req.parse_setup_info()
        if self.req and hasattr(self.req, "setup_info") and self.req.setup_info:
            return self.req.setup_info.version, True
        elif self._line_instance and self._line_instance.setup_info:
            return self._line_instance.setup_info.version, True

        return None, False

    def run_requires(
        self, sources: Optional[List[str]] = None, finder: Optional[PackageFinder] = None
    ) -> Dict[str, Any]:
        if self.line_instance and self._line_instance.setup_info:
            info_dict = self.line_instance.setup_info.as_dict()
        else:
            if not finder:
                from .dependencies import get_finder

                finder = get_finder(sources=sources)
            with global_tempdir_manager():
                setup_info = SetupInfo.from_requirement(self, finder=finder)
                if setup_info is None:
                    return {}
                info_dict = setup_info.as_dict()
                if self.req:
                    self.req.setup_info = setup_info
                if self.req._has_hashed_name and info_dict.get("name"):
                    self.req.name = self.name = info_dict["name"]
                    if self.req.req.name != info_dict["name"]:
                        self.req.req.name = info_dict["name"]
        return info_dict

    def merge_markers(self, markers: Union[str, Marker]) -> "Requirement":
        if not markers:
            return self
        if not isinstance(markers, Marker):
            markers = Marker(markers)
        _markers = []  # type: List[Marker]
        ireq = self.ireq
        if ireq and ireq.markers:
            ireq_marker = ireq.markers
            _markers.append(str(ireq_marker))
        _markers.append(str(markers))
        marker_str = " and ".join([normalize_marker_str(m) for m in _markers if m])
        self.markers = marker_str
        new_marker = Marker(marker_str)
        new_ireq = getattr(self, "ireq", None)
        if new_ireq and new_ireq.req:
            new_ireq.req.marker = new_marker
        if self.req.req:
            self.req.req = new_marker


def file_req_from_parsed_line(parsed_line) -> FileRequirement:
    path = parsed_line.relpath if parsed_line.relpath else parsed_line.path
    pyproject_requires = None  # type: Optional[Tuple[str, ...]]
    if parsed_line.pyproject_requires is not None:
        pyproject_requires = tuple(parsed_line.pyproject_requires)
    pyproject_path = (
        Path(parsed_line.pyproject_toml) if parsed_line.pyproject_toml else None
    )
    req_dict = {
        "setup_path": parsed_line.setup_py,
        "path": path,
        "editable": parsed_line.editable,
        "extras": parsed_line.extras,
        "uri_scheme": parsed_line.preferred_scheme,
        "link": parsed_line.link,
        "uri": parsed_line.uri,
        "pyproject_requires": pyproject_requires,
        "pyproject_backend": parsed_line.pyproject_backend,
        "pyproject_path": pyproject_path,
        "parsed_line": parsed_line,
        "req": parsed_line.requirement,
        "_setup_info": parsed_line.setup_info,
    }
    if parsed_line.name is not None:
        req_dict["name"] = parsed_line.name
    return FileRequirement(**req_dict)  # type: ignore


def vcs_req_from_parsed_line(parsed_line) -> VCSRequirement:
    line = "{0}".format(parsed_line.line)
    if parsed_line.editable:
        line = "-e {0}".format(line)
    if parsed_line.url is not None:
        link = create_link(
            build_vcs_uri(
                vcs=parsed_line.vcs,
                uri=parsed_line.url,
                name=parsed_line.name,
                ref=parsed_line.ref,
                subdirectory=parsed_line.subdirectory,
                extras=list(parsed_line.extras),
            )
        )
    else:
        link = parsed_line.link
    pyproject_requires = ()
    if parsed_line.pyproject_requires is not None:
        pyproject_requires = tuple(parsed_line.pyproject_requires)
    vcs_dict = {
        "setup_path": parsed_line.setup_py,
        "path": parsed_line.path,
        "editable": parsed_line.editable,
        "vcs": parsed_line.vcs,
        "ref": parsed_line.ref,
        "subdirectory": parsed_line.subdirectory,
        "extras": parsed_line.extras,
        "uri_scheme": parsed_line.preferred_scheme,
        "link": link,
        "uri": parsed_line.uri,
        "pyproject_requires": pyproject_requires,
        "pyproject_backend": parsed_line.pyproject_backend,
        "pyproject_path": Path(parsed_line.pyproject_toml)
        if parsed_line.pyproject_toml
        else None,
        "parsed_line": parsed_line,
        "req": parsed_line.requirement,
        "base_line": line,
    }
    if parsed_line.name:
        vcs_dict["name"] = parsed_line.name
    return VCSRequirement(**vcs_dict)  # type: ignore


def named_req_from_parsed_line(parsed_line):
    # type: (Line) -> NamedRequirement
    if parsed_line.name is not None:
        return NamedRequirement(
            name=parsed_line.name,
            version=parsed_line.specifier,
            req=parsed_line.requirement,
            extras=parsed_line.extras,
            editable=parsed_line.editable,
            parsed_line=parsed_line,
        )
    return NamedRequirement.from_line(parsed_line.line)
