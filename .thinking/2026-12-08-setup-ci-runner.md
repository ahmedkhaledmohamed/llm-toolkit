# Setup CI runner compatibility

## Problem Framing
The newly published minimum-Python job stopped during environment setup because the default Ubuntu runner had advanced to a release without the requested Python build. Application tests did not start in that job.

## Approach
The assistant inspected the failed CI log and the upstream Python build manifest, then pinned the workflow to Ubuntu 24.04, which provides Python 3.9 builds. The existing Python version matrix and test commands remain unchanged.

## Outcome
This record is a manual synthesis of the visible investigation. The runner change is prepared for exact-diff approval; remote execution remains to be verified after publication.
