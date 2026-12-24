[![Build and publish images](https://github.com/Feleuxens/startnummer/actions/workflows/images.yml/badge.svg)](https://github.com/Feleuxens/startnummer/actions/workflows/images.yml)

# Startnummer

Startnummer helps sports photographers turn photos and an optional competition
roster into reviewed captions. Import an album, analyze it, correct names and disciplines,
then apply approved descriptions to **Leafshutter** or **Chevereto 4.5.9**. Both can
also receive photos they don't have yet.

Your photos, roster, names, and captions stay available when you reopen an album.
Extracted face data is temporary and is discarded when you finish face review.

## Get started

Follow the [Docker quick start](docs/docker.md) to install Startnummer, create the
first administrator, and analyze a small album. Linux deployments use Docker;
CPU is the default. Intel OpenVINO and NVIDIA workers are also available.

For a Mac, follow [native installation](docs/devices.md) to use Apple silicon
through CoreML and the Neural Engine.

## What you can do

- Import photos from Leafshutter or Chevereto, or upload JPEG, PNG, and WebP files.
- Load a roster from a my.raceresult.com event, or from a Competitoroverview or
  Resultoverview URL or HTML file, or work without one.
- Load both handball teams from a handball4all match report and caption players with
  their team and shirt number.
- Caption running events with their own race names and, if you like, placings.
- Match athletes using bib reads and face matches within the album.
- Correct a caption, assign a person from the roster, or name a detected face.
- Assign one discipline to a sequence of photos.
- Review and approve captions before replacing gallery descriptions.
- Publish an album to another gallery, such as a Chevereto album or uploaded
  photos to Leafshutter.
- Choose the recognition models, and compare models and thresholds on your own album.
- Keep private workspaces for several users and invite new accounts.

Gallery access is administrator-managed. Other users can upload, analyze, and
review their own photos. Uploaded photos have no gallery destination; Startnummer
does not match them to existing images by filename.

## Guides

| I want to…                                    | Read                                   |
| --------------------------------------------- | -------------------------------------- |
| Install or build the Docker images            | [Docker quick start](docs/docker.md)   |
| Import, review, and publish an album          | [Review an album](docs/review.md)      |
| Connect Leafshutter                           | [Leafshutter](docs/leafshutter.md)     |
| Connect Chevereto                             | [Chevereto](docs/chevereto.md)         |
| Invite users or change registration settings  | [Accounts](docs/accounts.md)           |
| Set up two-factor authentication or passkeys  | [Accounts](docs/accounts.md)           |
| Set up HTTPS with Nginx                       | [Reverse proxy](docs/reverse-proxy.md) |
| Check status, change limits, or update        | [Operations](docs/operations.md)       |
| Back up or recover saved work                 | [Backups](docs/backups.md)             |
| Choose an accelerator or install natively     | [Device profiles](docs/devices.md)     |
| Choose or compare models and thresholds       | [Models](docs/models.md)               |
| Find the best settings on reviewed albums     | [Tuning](docs/tuning.md)               |
| Choose an image tag or publish a release      | [Container releases](docs/releases.md) |
| Run the app locally and contribute            | [Development](docs/development.md)     |
| Understand persistence and face-data handling | [Architecture](docs/architecture.md)   |

Startnummer stores its own data in PostgreSQL, separately from the gallery's
database. Keep regular [backups](docs/backups.md) of saved work and server
configuration. Publishing changes gallery descriptions or adds photos only after
review and confirmation.
