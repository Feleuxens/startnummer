# Choose and test models

Startnummer uses three models for each photo: one finds people, one recognizes faces,
and one reads numbers. Administrators can choose them, adjust their thresholds, and
compare them on a saved album before changing anything.

## Compare models on an album

Use an album you have already reviewed. Its approved photos are the reference for
people named correctly, wrongly, or not at all.

1. Open **Model tests** and choose the album.
2. Choose one or more models in each group, and one or more devices. The list shows
   the devices your worker can use; a [device profile](devices.md) decides which.
3. Set **Keep open afterwards**, and choose **Start test**.

The first use of a model downloads it. Albums waiting for analysis go first, and a
running test is not interrupted, so other albums may have to wait for it. Your
album's captions, approvals, and face session don't change.

When the models finish, the table shows each combination:

| Column           | Meaning                                                                        |
| ---------------- | ------------------------------------------------------------------------------ |
| Correct          | People named as in the approved caption                                        |
| Wrong            | People named who are not in the approved caption, even if the photo shows them |
| Missed           | People in the approved caption who were not named                              |
| Photos to review | Photos Startnummer would not suggest approving without a look                  |
| Time per photo   | The three models one after another, without loading them or decoding photos    |

People you excluded from a caption count neither way. The reference is the names assigned
in the review; a caption you typed by hand is not read. Without approved photos, or
without a roster, the test shows only how the setups differ.

Compare times only between tests that ran without other analyses at the same time.

## Look through the photos

Choose **Look through photos**, or select a photo under **Photos**. It opens large, with
the approved caption and every setup's result beside it. Correct and wrong people are
marked, and missed people are listed. Use **Previous photo** and **Next photo** or the
arrow keys.

Under **Photos**, **Show** limits this to photos where setups differ, where people are
wrong or missed, or that a threshold changed. **Compare with** limits it to one other setup.
Look through the photos before the test closes; results for single photos are not saved.

## Try thresholds

Select a setup and move a slider. The counts update without running the models again,
and brackets show the difference. Photos then also show the result before the change.

- **Keep these counts** saves the current thresholds and counts with the test.
- **Use as default** saves the models and thresholds for albums you analyze from now on.
  One album is little evidence. Try albums with other sports, light, and distances first.

A test closes after the time you chose, or earlier when you close it, sign out, delete
the album, or restart the worker. Then only its settings, counts, and timings remain.
To try other thresholds after that, start it again.

## Change the default

Open **Administration → Models and thresholds**. Each model keeps its own detection and
similarity values, because the same number means something different for another model.
Changes apply to albums analyzed afterwards. An analyzed album shows which models it used.

The device for normal analysis is set on the worker; see [Device profiles](devices.md).

## Licenses

| Model                 | Task    | Published license            | Commercial use without buying a license |
| --------------------- | ------- | ---------------------------- | --------------------------------------- |
| YOLO11n pose          | People  | AGPL-3.0                     | Only under the AGPL's terms             |
| RTMO-s, RTMO-m        | People  | Apache-2.0                   | Yes                                     |
| InsightFace buffalo_l | Faces   | Non-commercial research only | No                                      |
| YuNet + AuraFace      | Faces   | MIT + Apache-2.0             | Yes                                     |
| YuNet + SFace         | Faces   | MIT + Apache-2.0             | Yes                                     |
| PP-OCRv6              | Numbers | Apache-2.0                   | Yes                                     |

YOLO11n pose and buffalo_l are the defaults. Choose replacements for both if you need
commercial use. A license covers the model file; it doesn't prove the rights to the
photos the model was trained on. RTMO's authors advise checking the terms of its training
datasets, and the sources of SFace's and AuraFace's training photos are not published in detail.

The starting thresholds of the replacement models have not been tuned on real albums.
To find better ones automatically, [tune them on your albums](tuning.md).
