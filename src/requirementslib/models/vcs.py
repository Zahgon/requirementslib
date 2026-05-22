import importlib
import os
import sys
from typing import Any, Optional, Tuple

from pip._internal.utils.temp_dir import global_tempdir_manager
from pip._internal.vcs.versioncontrol import VcsSupport
from pip._vendor.pyparsing.core import cached_property
from pydantic import BaseModel, Field

from .common import ReqLibBaseModel
from .url import URI


class VCSRepository(ReqLibBaseModel):
    url: str
    name: str
    checkout_directory: str
    vcs_type: str
    parsed_url: Optional[URI] = Field(default_factory=None)
    subdirectory: Optional[str] = None
    commit_sha: Optional[str] = None
    ref: Optional[str] = None
    repo_backend: Any = None
    clone_log: Optional[str] = None
    DEFAULT_RUN_ARGS: Optional[Any] = None

    class Config:
        validate_assignment = True
        arbitrary_types_allowed = True
        allow_mutation = True
        include_private_attributes = True
        keep_untouched = (cached_property,)

    def __init__(self, **data):
        super().__init__(**data)
        self.parsed_url = self.get_parsed_url()
        self.repo_backend = self.get_repo_backend()

    def get_parsed_url(self) -> URI:
        return URI.parse(self.url)





    def update(self, ref: str) -> None:
        target_ref = self.repo_backend.make_rev_options(ref)
        self.repo_backend.update(self.checkout_directory, self.url, target_ref)
        self.commit_sha = self.commit_hash


