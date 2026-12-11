# Try the web app on your computer

The [web app](web-app.md) copies images, datasets and projects from another OMERO server into
ours, from a browser. This page shows you how to run it on your own computer and copy one test
dataset. Everything runs in Docker, with its own small OMERO server. No real server is touched.

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/) (or Docker with
Compose) and git. It takes about 20 minutes, most of it waiting. Run every command in a terminal.

## 1. Start it

```bash
git clone -b feat/add-web-app https://github.com/ScilifelabDataCentre/omero-transfer.git
cd omero-transfer
docker compose --profile omero up -d --build
```

You should see a list of containers, each `Started`. The first time takes several minutes,
longer on a Mac with Apple Silicon. Run all later commands in this same `omero-transfer` folder.

## 2. Make your account

```bash
docker compose exec web python manage.py migrate
docker compose exec web python manage.py createsuperuser
```

The second command asks for a username, an email (you can leave it empty) and a password.
Remember them: this is your login for the app.

## 3. Add test data

Wait 2 minutes after step 1, so the local OMERO has time to start. Then:

```bash
docker compose --profile omero run --rm --build test
```

This runs the tests that talk to the local OMERO. They also leave test data behind: the groups
`src-lab` and `dst-lab`, the user `alice` (password `alice-pw`, a member of both groups), and
datasets named `nor821-flow` with one image each. You should see `11 passed` at the end. It takes
about 3 minutes.

Now find the ID of a dataset to copy:

```bash
docker compose exec worker sh -c 'export OMERO_SESSIONDIR=$(mktemp -d); omero login -s omero-server -u alice -w alice-pw -g src-lab -q </dev/null >/dev/null 2>&1; omero hql -q --style plain "select d.id, d.name, count(l) from Dataset d left join d.imageLinks l group by d.id, d.name"'
```

Each line is `row, ID, name, number of images`. Pick a line that ends in `1`, and note its ID.

## 4. Add the servers

Open <http://localhost:8000> and log in with your account from step 2, then click the
**Admin** tab. Next to
**Omero servers**, click **Add**, and add these two. Both point to the same local OMERO: one plays
another platform's server, the other plays ours.

| Name | Host | Port | OMERO.web URL | Ours (receives data) |
|---|---|---|---|---|
| Local A | `omero-server` | `4064` | `http://localhost:4080/` | not ticked |
| Local B | `omero-server` | `4064` | `http://localhost:4080/` | ticked |

A server that is ticked can only be the target. A server that is not ticked can only be the
source.

## 5. Get a session token

On a real server, users get a session token from OMERO.web. There is no OMERO.web here, so this
command gives you one instead:

```bash
docker compose exec worker sh -c 'export OMERO_SESSIONDIR=$(mktemp -d); omero login -s omero-server -u alice -w alice-pw -q </dev/null >/dev/null 2>&1; omero sessions key'
```

You should see something like `e04e8998-978c-4528-acb8-be1c5b92226b`. Copy it.

## 6. Copy a dataset

Open <http://localhost:8000>, click the **New transfer** tab, and fill in:

| Box | Type or choose |
|---|---|
| What to transfer | `Dataset:` and the ID from step 3, for example `Dataset:28` |
| Source: Server | Local A |
| Source: Log in with | Username and password |
| Source: Username, Password | `alice`, `alice-pw` |
| Source: Group | `src-lab` |
| Target: Server | Local B |
| Target: Session token | the token from step 5 |
| Target: Group | `dst-lab` |

Click **Check and start transfer**. If a box is wrong, the error shows next to it. Otherwise you
see the transfer's page, and its log grows as the app packs the dataset.

## 7. Check the result

After the pack, the unpack starts by itself with the target token from the form. If that login
has closed by then, the page says **Waiting for you to log in to the target** instead: run step 5
again, paste the new token, and click **Log in and unpack**.

A few seconds after the unpack starts, the page says **Check the result**, with a link to the new dataset and a
checklist. The link does not open here, because there is no local OMERO.web. Click
**I checked it — delete the archive**. The transfer is now `completed`, and the **Transfers**
tab lists it under **Finished**.

Other things to try: a wrong group or password, **Cancel transfer** during a pack, or Local B as
the source (it is not in the list).

## 8. Stop it

```bash
docker compose --profile omero down
```

This keeps your data for next time; start again with the last command in step 1. To delete
everything, add `-v` to the command above.

## If something goes wrong

| What you see | What to do |
|---|---|
| `port is already allocated` in step 1 | Another program uses port 8000 or 4064. Stop it, then run step 1 again. |
| Step 3 ends with `11 errors` instead of `11 passed` | The local OMERO was still starting. Wait 2 minutes and run it again. |
| A server is missing from a list in step 6 | Check the **Ours (receives data)** tick in step 4. |
| The token is refused | It expired. Get a new one with step 5. |
