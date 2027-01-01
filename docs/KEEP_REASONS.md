# Keep and delete reasons

When you tell Curatarr why you keep something or why it can go, that
reason counts for more than the one title. "I keep everything with this
actor" protects that actor's other films too. "No more of this franchise"
moves its other parts up the Deletions list. This page explains how that
works.

> *TL;DR: what you say about one title is read as a reason, and the reason
> is applied to every title it fits.*

## Where the reasons come from

Curatarr reads five places:

- **Chat.** What you say about keeping or valuing something. A chat remark
  that you hate something or find it boring isn't read as a reason. Say
  that in one of the other places.
- **The Keep and Delete dialogs.** The reason you type there.
- **The note on a card.** What you write into the field on a proposal.
- **Recommendations.** What you answer when Curatarr asks how a title it
  recommended was.
- **Deletion discussions.** Your own messages in a discussion that ended
  with a Keep or a Delete. Only your words, not the curator's.

A plain "deleted" without a reason gives nothing to read and is skipped.

## How a sentence becomes a reason

A night job, **Keep and delete reasons** (Activity shows it), hands each
new statement to the curator model and asks for the reasons in it. One
sentence can hold several. Each reason gets:

- **a kind**: one title only, a franchise, a person (actor, director,
  band, a named character), a theme, a style, a genre, a format, or who you
  watch it with;
- **a direction**: keep things with this, or don't;
- **a strength**: mild ("seems fine"), clear ("I value"), strong ("love",
  "hate", "never");
- **a reach**: this title only, its franchise, or any title.

The answer is checked before it is stored. A verdict like "well made" or
"boring" is no reason that carries to other titles, so it stays with its
one title. A role without a name ("the lead actor") is dropped. "No laugh
track" becomes "don't want laugh tracks", not "keep laugh tracks".

The job runs only while the card is free, like every model task. A chat
or a game stops it, and it picks up where it left off. **Keep working**
gives it longer runs.

## How a reason is matched

Each kind is matched against data of its own kind, not against the
synopsis:

| Reason | Matched against |
|---|---|
| A title | that title |
| A franchise | the Radarr collection, or the series name |
| A person | the cast, crew and character lists |
| A genre | the genres from Radarr, Sonarr and Lidarr |
| A theme or style | the title's own theme phrases, by meaning |

A format, or who you watch it with, is stored but not matched against
other titles, and moves no score.

A few guards keep one remark from spreading too far:

- A genre counts once two statements give it, or one strong one does, or
  one comment you gave to several titles at once.
  "Anime" is no genre inside the anime library.
- A theme said once, in the discussion of a single title, stays with that
  title. Say it again or say it strongly and it counts everywhere.
- A reason that fits more than a tenth of the titles in view says nothing
  about any one of them and is left out.
- Something you said both ways ("keep" once, "don't want" once) cancels
  out. That's also how you change your mind: say in a chat that you do
  want to keep it, or give the opposite reason when you delete something.
- If you said you keep something for someone else in the household, your
  "don't like it" stays with that one title.

## What a reason does

On the Deletions list a keep reason lowers a title's score and a delete
reason raises it:

| Reason | Points |
|---|---|
| This title | 45 |
| Franchise | 30 |
| Person | 20 |
| Genre, theme, style | 8 |

Mild counts half. Strong counts one and a half times, or two and a half
times for a theme or style, so "I hate sports anime" weighs as much as a
person. All keep reasons together move a title by 45 points at most, and
so do all delete reasons. A delete reason for just one title moves nothing
on its own: that title already got your Keep or Delete.

A comment on a bulk delete is stored and counted once, however many titles
went with it. Reasons count for every title in the deletion run, so a delete
reason can bring up a title from far down the list.

**Why?** under a card names each reason in your words and where you said
it, for example "You value Person A's work (you said so in a chat)".
The curator gets the same lines when it judges a title, so its verdict and
the score agree on what you said.

## What stays private

The reasons are stored per member, in your own database, and only used
to score Deletions. **Delete data** on a member removes theirs.
See [PRIVACY.md](PRIVACY.md).

> *TL;DR: the reasons stay on your server, per member, and go with
> Delete data.*
