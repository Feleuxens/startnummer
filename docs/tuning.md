# Tune models on your albums

Let a computer try thousands of settings on albums you have already reviewed, and get a
report with the best models and thresholds. It runs unattended, for example overnight on
a PC with an NVIDIA card. Your server and its albums stay untouched.

You need a [backup](backups.md) with reviewed albums. Use at least five from different
events; more give a more reliable result. Albums without a roster or approved photos are
skipped. For a comparison without this preparation, use [Model tests](models.md).

## 1. Copy a backup to the PC

[Create a backup](backups.md#create-an-archive) on the server and copy it into an empty
folder on the PC. It contains your photos and names, so delete it when you are done.
The PC needs free disk space of about twice the backup's size.

## 2. Check the models

Install the NVIDIA driver and the NVIDIA Container Toolkit, then run this in the folder
with the backup:

```sh
docker run --rm --gpus all \
  -v startnummer-tuning-models:/data/models -v "$PWD":/tuning \
  ghcr.io/feleuxens/startnummer-worker:nvidia-edge \
  python -m startnummer.app.manage tune /tuning/startnummer.snbak \
  --output /tuning/report --backend cuda --check
```

This downloads the models and tries each one on three photos. Continue when it prints
**Every model works.** If it cannot read the backup or write the report, make sure the
folder belongs to user ID 1000.

## 3. Start tuning

Run the same command without `--check`:

```sh
docker run --rm --gpus all \
  -v startnummer-tuning-models:/data/models -v "$PWD":/tuning \
  ghcr.io/feleuxens/startnummer-worker:nvidia-edge \
  python -m startnummer.app.manage tune /tuning/startnummer.snbak \
  --output /tuning/report --backend cuda
```

First every model reads every photo, with the remaining time shown for each model. Then
the search tries models, thresholds, and photo sizes for up to three hours; change this with
`--hours`. Ctrl+C during the search ends it early and still writes the report. A crash
or restart means starting again, because face data is never saved.

### Use only some albums

Every run, including the check, writes `report/albums.csv` with a number for each album. Choose
albums whose captions you reviewed carefully, from at least four different events so that some can
be kept for the final check. Add their numbers to the command:

```sh
--albums 1-3,15-30
```

Use a new output folder to keep the earlier report. The numbers belong to this backup; after
creating another one, run the check again to get the new list.

### Leave out a model

Add `--without` for a model you would never use, for example because it is too slow. Repeat it
to leave out more:

```sh
--without ppocrv6-medium
```

`--help` lists the names of all models.

## 4. Read the report

`report/report.md` shows the best settings next to your current ones. **Cost** is the work
to correct 100 people: 1 for a missed person, 5 for a wrong one, and 0.5 for naming
someone you had excluded from the caption.

Look at **Is it really better?** first. About a quarter of the albums are kept out of
the search and used only there. If it says **no clear difference**, prefer the setup with the
license or speed you like better.

`report.md` and `report.json` contain only counts and settings, so you can share them. `albums.csv`
and `check-these.csv` contain names.

## 5. Correct the reference

People who are in a photo but not in its approved caption count as wrong, which can punish
a model for being right. `check-these.csv` lists people that at least half of the setups
named anyway. Fill in **answer** for as many as you like:

| Answer       | Meaning                                                |
| ------------ | ------------------------------------------------------ |
| `caption`    | In the photo, and belongs in the caption               |
| `background` | In the photo, but rightly left out of the caption      |
| `wrong`      | Not in the photo; the same as leaving the answer empty |

Save it as CSV. Then run the command from step 3 again with
`--answers /tuning/report/check-these.csv` and another output folder, such as
`--output /tuning/report-2`.

## 6. Use the result

Enter the values under **Administration → Models and thresholds**. They apply to albums
you analyze from then on. Then remove the backup, the report, and the downloaded models from the PC:

```sh
docker volume rm startnummer-tuning-models
```
