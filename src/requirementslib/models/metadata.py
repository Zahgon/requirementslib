import io
import json
import logging
import operator
import os
import zipfile
from collections import defaultdict
from datetime import datetime
from functools import reduce
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple, Union

import pip._vendor.requests as requests
from pip._vendor.distlib import wheel
from pip._vendor.distlib.metadata import Metadata
from pip._vendor.packaging.markers import Marker
from pip._vendor.packaging.requirements import Requirement as PackagingRequirement
from pip._vendor.packaging.specifiers import Specifier, SpecifierSet
from pip._vendor.packaging.tags import Tag
from pip._vendor.packaging.version import _BaseVersion, parse
from pydantic import BaseModel, Field, validator
from pydantic.json import pydantic_encoder

from ..fileutils import open_file
from .common import ReqLibBaseModel
from .markers import (
    get_contained_extras,
    get_contained_pyversions,
    get_without_extra,
    get_without_pyversion,
    marker_from_specifier,
    merge_markers,
    normalize_specifier_set,
)
from .requirements import Requirement
from .setup_info import SetupInfo
from .utils import filter_dict, get_pinned_version, is_pinned_requirement

ch = logging.StreamHandler()
formatter = logging.Formatter("%(asctime)s %(levelname)s: %(message)s")
ch.setFormatter(formatter)
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

VALID_ALGORITHMS = {
    "sha1": 40,
    "sha3_224": 56,
    "sha512": 128,
    "blake2b": 128,
    "sha256": 64,
    "sha384": 96,
    "blake2s": 64,
    "sha3_256": 64,
    "sha3_512": 128,
    "md5": 32,
    "sha3_384": 96,
    "sha224": 56,
}

PACKAGE_TYPES = {
    "sdist",
    "bdist_wheel",
    "bdist_egg",
    "bdist_dumb",
    "bdist_wininst",
    "bdist_rpm",
    "bdist_msi",
    "bdist_dmg",
}


class PackageEncoder(json.JSONEncoder):




def validate_digest(algorithm, value) -> None:
    expected_length = VALID_ALGORITHMS[algorithm.lower()]
    if len(value) != expected_length:
        raise ValueError(
            "Expected a digest of length {0!s}, got one of length {1!s}".format(
                expected_length, len(value)
            )
        )
    return None










class Dependency(ReqLibBaseModel):
    name: str
    requirement: PackagingRequirement
    specifier: SpecifierSet
    extras: Tuple[str, ...] = tuple()
    from_extras: Optional[str] = None
    python_version: Any = ""
    parent: Optional["Dependency"] = None
    markers: Optional[Marker] = None
    _specset_str: str = ""
    _python_version_str: str = ""
    _marker_str: str = ""

    class Config:
        validate_assignment = True
        arbitrary_types_allowed = True
        allow_mutation = True
        include_private_attributes = True
        # keep_untouched = (cached_property,)

    def __hash__(self):
        # type: () -> int
        return hash(self.name)

    def __str__(self):
        # type: () -> str
        return str(self.requirement)



    @classmethod
    def from_requirement(cls, req, parent=None):
        # type: (PackagingRequirement, Optional["Dependency"]) -> "Dependency"
        from_extras, marker, python_version = None, None, None
        specset_str, py_version_str, marker_str = "", "", ""
        if req.marker:
            marker = Marker(str(req.marker))
            from_extras = next(iter(list(get_contained_extras(marker))), None)
            python_version = get_contained_pyversions(marker)
            marker = get_without_extra(get_without_pyversion(marker))
            if not str(marker) or not marker or not marker._markers:
                marker = None
            req.marker = marker
            if marker is not None:
                marker_str = str(marker)
        if req.specifier:
            specset_str = str(req.specifier)
        if python_version:
            py_version_str = str(python_version)
        return cls(
            name=req.name,
            specifier=req.specifier,
            extras=tuple(sorted(set(req.extras)))
            if req.extras is not None
            else req.extras,
            requirement=req,
            from_extras=from_extras,
            python_version=python_version,
            markers=marker,
            parent=parent,
            specset_str=specset_str,
            python_version_str=py_version_str,
            marker_str=marker_str,
        )




class Digest(BaseModel):
    algorithm: str
    value: str

    class Config:
        frozen = True

    def __str__(self):
        return f"{self.algorithm}:{self.value}"

    @classmethod
    def create(cls, algorithm: str, value: str) -> "Digest":
        if algorithm not in VALID_ALGORITHMS.keys():
            raise ValueError("Invalid algorithm")
        validate_digest(algorithm, value)
        return cls(algorithm=algorithm, value=value)







def instance_check_converter(expected_type=None, converter=None):

    return _converter


class ParsedTag(BaseModel):
    marker_string: Optional[str] = None
    python_version: Optional[str] = None
    platform_system: Optional[str] = None
    abi: Optional[str] = None

    class Config:
        frozen = True


def parse_tag(tag) -> ParsedTag:
    """Parse a :class:`~packaging.tags.Tag` instance.

    :param :class:`~packaging.tags.Tag` tag: A tag to parse
    :return: A parsed tag with combined markers, supported platform and python version
    """
    platform_system = None
    python_version = None
    version = None
    marker_str = ""
    if tag.platform.startswith("macos"):
        platform_system = "Darwin"
    elif tag.platform.startswith("manylinux") or tag.platform.startswith("linux"):
        platform_system = "Linux"
    elif tag.platform.startswith("win32"):
        platform_system = "Windows"
    if platform_system:
        marker_str = 'platform_system == "{}"'.format(platform_system)
    if tag.interpreter:
        version = tag.interpreter[2:]
        py_version_str = ""
        if len(version) == 1:
            py_version_str = ">={}.0,<{}".format(version, str(int(version) + 1))
        elif len(version) > 1 and len(version) <= 3:
            # reverse the existing version so we can add 1 to the first element
            # and re-reverse, generating the new version, e.g. [3, 2, 8] =>
            # [8, 2, 3] => [9, 2, 3] => [3, 2, 9]
            next_version_list = list(reversed(version[:]))
            next_version_list[0] = str(int(next_version_list[0]) + 1)
            next_version = ".".join(list(reversed(next_version_list)))
            version = ".".join(version)
            py_version_str = ">={},<{}".format(version, next_version)
        else:
            py_version_str = "{0}".format(version)
        python_version = marker_from_specifier(py_version_str)
    if python_version:
        if marker_str:
            marker_str = "{0} and {1!s}".format(marker_str, python_version)
        else:
            marker_str = str(python_version)
    return ParsedTag(
        marker_string=marker_str,
        python_version=version,
        platform_system=platform_system,
        abi=tag.abi,
    )


class ReleaseUrl(BaseModel):
    md5_digest: Digest
    packagetype: str
    upload_time: datetime
    upload_time_iso_8601: datetime
    size: int
    url: str
    digests: Any
    name: Optional[str] = None
    comment_text: str = ""
    yanked: bool = False
    downloads: int = -1
    filename: str = ""
    has_sig: bool = False
    python_version: Optional[str] = "source"
    requires_python: Optional[str] = None
    tags: List[ParsedTag] = []




    @property
    def markers(self):
        if self.requires_python:
            return marker_from_specifier(self.requires_python)
        return None





    @classmethod
    def create(cls, release_dict: Dict, name: Optional[str] = None) -> "ReleaseUrl":
        valid_digest_keys = set("{0}_digest".format(k) for k in VALID_ALGORITHMS.keys())
        digest_keys = set(release_dict.keys()) & valid_digest_keys
        creation_kwargs = {k: v for k, v in release_dict.items() if k not in digest_keys}
        if name is not None:
            creation_kwargs["name"] = name
        for k in digest_keys:
            digest = release_dict[k]
            if not isinstance(digest, str):
                raise TypeError("Digests must be strings, got {!r}".format(digest))
            creation_kwargs[k] = Digest.create(k.replace("_digest", ""), digest)
        release_url = cls(**filter_dict(creation_kwargs))
        if release_url.is_wheel:
            supported_tags = [
                parse_tag(Tag(*tag)) for tag in wheel.Wheel(release_url.url).tags
            ]
            release_url.tags = supported_tags
        return release_url


def create_release_urls_from_list(urls, name=None) -> List[ReleaseUrl]:
    url_list = []
    for release_dict in urls:
        if isinstance(release_dict, ReleaseUrl):
            if name and not release_dict.name:
                release_dict.name = name
            url_list.append(release_dict)
            continue
        url_list.append(ReleaseUrl.create(release_dict, name=name))
    return url_list


class ReleaseUrlCollection(BaseModel, Sequence):
    urls: List[ReleaseUrl] = []
    name: Optional[str] = None

    class Config:
        frozen = True

    @classmethod
    def create(cls, urls, name: Optional[str] = None) -> "ReleaseUrlCollection":
        return cls(urls=create_release_urls_from_list(urls), name=name)



    def __iter__(self) -> Iterator[ReleaseUrl]:
        return iter(self.urls)

    def __getitem__(self, key: int) -> ReleaseUrl:
        return self.urls.__getitem__(key)

    def __len__(self) -> int:
        return len(self.urls)





def convert_release_urls_to_collection(urls=None, name=None) -> ReleaseUrlCollection:
    if urls is None:
        urls = []
    urls = create_release_urls_from_list(urls, name=name)
    return ReleaseUrlCollection.create(urls, name=name)


class Release(BaseModel, Sequence):
    version: str
    urls: ReleaseUrlCollection
    name: Optional[str] = None

    class Config:
        frozen = True

    def __iter__(self) -> Iterator[ReleaseUrlCollection]:
        return iter(self.urls)

    def __getitem__(self, key: int) -> ReleaseUrl:
        return self.urls[key]

    def __len__(self) -> int:
        return len(self.urls)









def get_release(version, urls, name=None) -> Release:
    release_kwargs = {"version": version, "name": name}
    if not isinstance(urls, ReleaseUrlCollection):
        release_kwargs["urls"] = convert_release_urls_to_collection(urls, name=name)
    else:
        release_kwargs["urls"] = urls
    return Release(**release_kwargs)  # type: ignore


def get_releases_from_package(releases, name=None) -> List[Release]:
    release_list = []
    for version, urls in releases.items():
        release_list.append(get_release(version, urls, name=name))
    return release_list


class ReleaseCollection(BaseModel):
    releases: List[Release] = []

    def __iter__(self) -> Iterator[Release]:
        return iter(self.releases)

    def __getitem__(self, key: str) -> Release:
        result = next(iter(r for r in self.releases if r.version == key), None)
        if result is None:
            raise KeyError(key)
        return result

    def __len__(self) -> int:
        return len(self.releases)







    @classmethod
    def load(cls, releases, name: Optional[str] = None) -> "ReleaseCollection":
        if not isinstance(releases, list):
            releases = get_releases_from_package(releases, name=name)
        return cls(releases=releases)

    class Config:
        frozen = True








class PackageInfo(ReqLibBaseModel):
    name: str
    version: str
    package_url: str
    summary: Optional[str] = None
    author: Optional[str] = None
    keywords: Optional[Union[str, List[str]]] = []
    description: Optional[str] = ""
    download_url: Optional[str] = ""
    home_page: Optional[str] = ""
    license: Optional[str] = ""
    maintainer: Optional[str] = ""
    maintainer_email: Optional[str] = ""
    downloads: Optional[Dict[str, int]] = {}
    docs_url: Optional[str] = None
    platform: Optional[str] = ""
    project_url: Optional[str] = ""
    project_urls: Optional[Dict[str, str]] = {}
    requires_python: Optional[str] = None
    requires_dist: Optional[Any] = []
    release_url: Optional[str] = None
    description_content_type: Optional[str] = "text/md"
    bugtrack_url: Optional[str] = None
    classifiers: Optional[List[str]] = []
    author_email: Optional[str] = None
    markers: Optional[str] = None
    dependencies: Optional[Any] = None



    def create_dependencies(self, force=False) -> "PackageInfo":
        """Create values for **self.dependencies**.

        :param bool force: Sets **self.dependencies** to an empty tuple if it would be
            None, defaults to False.
        :return: An updated instance of the current object with **self.dependencies**
            updated accordingly.
        :rtype: :class:`PackageInfo`
        """
        pass






class Package(BaseModel):
    info: PackageInfo = Field(converter=convert_package_info)
    last_serial: int
    releases: ReleaseCollection = Field(
        converter=instance_check_converter(
            ReleaseCollection, convert_releases_to_collection
        )
    )
    urls: ReleaseUrlCollection = Field(
        default_factory=lambda: [],
        converter=instance_check_converter(
            ReleaseUrlCollection, convert_release_urls_to_collection
        ),
    )











    def as_dict(self) -> Dict[str, Any]:
        return self.dict()







