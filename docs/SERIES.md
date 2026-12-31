# Series builder

Write a whole video series in one JSON file, check it, then queue every episode in order.

## 1. Write the spec

See `tools/examples/sfm_series.json`. Fields:

- `series` (required): the series title.
- `style`: added to every shot.
- `mode`: `text_to_video` (default), `image_to_video`, or `video_recreate`.
- `resolution`, `video_length`, `num_inference_steps`, `seed`: passed to the model.
- `episodes`: 1 to 50 episodes, each with a `title` and 1 to 12 `shots` (text).

## 2. Check it (no GPU needed)

    python tools/series_build.py my_series.json --dry-run

This prints every episode and shot and queues nothing. Exit code 2 means the spec has a problem.

## 3. Queue it

Set `WANGP_API_KEY` if the server has one (the Colab site does, see cell 9).

    # on your computer, with ./run.sh running
    python tools/series_build.py my_series.json --api http://127.0.0.1:8000

    # on Colab, paste the Antwan site link from cell 9 as --api
    python tools/series_build.py my_series.json --api https://YOUR-SITE-LINK

Each episode is sent to the series endpoint, so its shots run in order on the normal queue.
The job IDs are saved to `data/series/<series>.json`. Watch progress in Jobs.

## Limits

- Jobs run one at a time, so total time is the sum of all shot render times.
- A spec can hold up to 600 shots. Each default clip is about 3.4 seconds (81 frames at 24 fps).
- Colab can stop a runtime after a while, which interrupts a long queue.
