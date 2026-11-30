from datetime import date, datetime, timedelta

from pyrosequel import Col, IntegrityError, Model, MultipleFound, NotFound, all_of, any_of, fn, foreign, primary_key

from .support import DatabaseTest, Post, Session, User


class ObjectsTest(DatabaseTest):
    async def test_add_sets_the_key(self) -> None:
        gecko = await self.db.add(User(name="gecko"))
        zed = await self.db.add(User(name="zed"))
        self.assertEqual((gecko.id, zed.id), (1, 2))
        self.assertEqual(await self.db.get(User, 2), zed)
        self.assertIsNone(await self.db.get(User, 3))

    async def test_save_and_remove(self) -> None:
        (gecko,) = await self.users("gecko")
        gecko.score, gecko.bio = 7, "hi"
        await self.db.save(gecko)
        self.assertEqual(await self.db.get(User, gecko.id), gecko)
        await self.db.remove(gecko)
        self.assertEqual(await self.db.select(User), [])
        with self.assertRaises(NotFound):
            await self.db.save(gecko)
        with self.assertRaises(NotFound):
            await self.db.remove(gecko)

    async def test_save_needs_a_key(self) -> None:
        with self.assertRaisesRegex(ValueError, "add the object first"):
            await self.db.save(User(name="new"))

    async def test_types_round_trip(self) -> None:
        user = await self.db.add(User(name="a", admin=True, born=date(2001, 2, 3)))
        when = datetime(2024, 10, 30, 12, 30)
        post = await self.db.add(Post(author=user.id, title="t", published=when, rating=4.5, data=b"\x00\x01"))
        self.assertEqual(await self.db.get(User, user.id), user)
        self.assertEqual(await self.db.get(Post, post.id), post)
        self.assertIs((await self.db.select(User.admin).one()), True)

    async def test_text_keys(self) -> None:
        (user,) = await self.users("a")
        await self.db.add(Session(token="abc", user=user.id))
        self.assertEqual(await self.db.get(Session, "abc"), Session(token="abc", user=user.id, last_seen=1000))

    async def test_constraints(self) -> None:
        await self.users("gecko")
        with self.assertRaises(IntegrityError):
            await self.db.add(User(name="gecko"))
        with self.assertRaises(IntegrityError):  # no such user
            await self.db.add(Post(author=99, title="t"))
        with self.assertRaises(IntegrityError):  # STRICT: wrong type
            await self.db.execute('INSERT INTO "users" ("name", "score") VALUES (?, ?)', ["x", "lots"])

    async def test_cascade(self) -> None:
        (user,) = await self.users("a")
        await self.db.add(Post(author=user.id, title="t"))
        await self.db.remove(user)
        self.assertEqual(await self.db.select(Post).count(), 0)


class SelectTest(DatabaseTest):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.gecko, self.zed, self.ann = await self.db.add_all(
            [User(name="gecko", score=5), User(name="zed", score=2, bio="hi"), User(name="Ann", score=9, admin=True)]
        )

    async def names(self, *conditions: object) -> list[str]:
        query = self.db.select(User.name).where(*conditions).order_by(User.id)  # pyright: ignore[reportArgumentType]
        return await query

    async def test_conditions(self) -> None:
        self.assertEqual(await self.names(User.score > 3), ["gecko", "Ann"])
        self.assertEqual(await self.names(User.score > 3, User.score < 9), ["gecko"])
        self.assertEqual(await self.names((User.score < 3) | User.admin), ["zed", "Ann"])
        self.assertEqual(await self.names(~User.admin & (User.name != "zed")), ["gecko"])
        self.assertEqual(await self.names(any_of(User.name == "zed", User.name == "Ann")), ["zed", "Ann"])
        self.assertEqual(await self.names(any_of()), [])
        self.assertEqual(await self.names(all_of()), ["gecko", "zed", "Ann"])
        query = self.db.select(User.name).where(User.score > 1).where(User.score < 6).order_by(User.id)
        self.assertEqual(await query, ["gecko", "zed"])

    async def test_none_means_is_null(self) -> None:
        self.assertEqual(await self.names(User.bio == None), ["gecko", "Ann"])  # noqa: E711
        self.assertEqual(await self.names(User.bio != None), ["zed"])  # noqa: E711
        self.assertEqual(await self.names(User.bio.is_null()), ["gecko", "Ann"])
        sql, params = self.db.select(User.id).where(User.bio == None).sql()  # noqa: E711
        self.assertEqual((sql, params), ('SELECT "users"."id" FROM "users" WHERE ("users"."bio" IS NULL)', []))

    async def test_arithmetic_keeps_its_order(self) -> None:
        self.assertEqual(await self.db.select((User.score + 1) * 2).where(User.id == self.gecko.id).one(), 12)
        self.assertEqual(await self.db.select(User.score + 1 * 2).where(User.id == self.gecko.id).one(), 7)
        self.assertEqual(await self.db.select(10 - User.score).where(User.id == self.gecko.id).one(), 5)
        self.assertEqual(await self.db.select(-User.score % 4).where(User.id == self.gecko.id).one(), -1)

    async def test_clauses_in_any_order(self) -> None:
        query = self.db.select(User.name).limit(1).order_by(User.score.desc()).where(User.score < 9)
        self.assertEqual(await query, ["gecko"])
        self.assertEqual(
            query.sql()[0],
            'SELECT "users"."name" FROM "users" WHERE ("users"."score" < ?) ORDER BY "users"."score" DESC LIMIT ?',
        )

    async def test_queries_are_values(self) -> None:
        everyone = self.db.select(User.name).order_by(User.id)
        admins = everyone.where(User.admin)
        self.assertEqual((await everyone, await admins), (["gecko", "zed", "Ann"], ["Ann"]))

    async def test_text(self) -> None:
        self.assertEqual(await self.names(User.name.like("a%")), ["Ann"])  # LIKE ignores case
        self.assertEqual(await self.names(User.name.startswith("a")), [])
        self.assertEqual(await self.names(User.name.startswith("An")), ["Ann"])
        self.assertEqual(await self.names(User.name.endswith("ko")), ["gecko"])
        self.assertEqual(await self.names(User.name.endswith("")), ["gecko", "zed", "Ann"])
        self.assertEqual(await self.names(User.name.contains("e")), ["gecko", "zed"])
        await self.users("50%_off")
        self.assertEqual(await self.names(User.name.contains("%_")), ["50%_off"])

    async def test_in_and_between(self) -> None:
        self.assertEqual(await self.names(User.name.in_(["zed", "Ann", "nobody"])), ["zed", "Ann"])
        self.assertEqual(await self.names(User.name.not_in(["zed"])), ["gecko", "Ann"])
        self.assertEqual(await self.names(User.id.in_([])), [])
        self.assertEqual(await self.names(User.score.between(2, 5)), ["gecko", "zed"])
        with self.assertRaisesRegex(TypeError, "not a single string"):
            User.name.in_("zed")

    async def test_subqueries(self) -> None:
        await self.db.add(Post(author=self.zed.id, title="t"))
        authors = self.db.select(Post.author)
        self.assertEqual(await self.names(User.id.in_(authors)), ["zed"])
        self.assertEqual(await self.names(User.id.not_in(authors)), ["gecko", "Ann"])

    async def test_order_limit_offset_page(self) -> None:
        by_score = self.db.select(User.name).order_by(User.score)
        self.assertEqual(await by_score, ["zed", "gecko", "Ann"])
        self.assertEqual(await by_score.offset(1), ["gecko", "Ann"])
        self.assertEqual(await by_score.limit(1).offset(1), ["gecko"])
        self.assertEqual(await by_score.page(2, size=2), ["Ann"])
        nulls_last = self.db.select(User.name).order_by(User.bio.asc(nulls="last"), User.id.desc())
        self.assertEqual(await nulls_last, ["zed", "Ann", "gecko"])
        with self.assertRaises(ValueError):
            by_score.page(0, size=2)

    async def test_first_one_count_exists(self) -> None:
        query = self.db.select(User).where(User.score > 3).order_by(User.score)
        self.assertEqual(await query.first(), self.gecko)
        self.assertEqual(await query.count(), 2)
        self.assertTrue(await query.exists())
        self.assertEqual(await query.limit(1).count(), 1)
        self.assertIsNone(await query.where(User.score > 100).first())
        self.assertFalse(await query.where(User.score > 100).exists())
        self.assertEqual(await query.where(User.admin).one(), self.ann)
        with self.assertRaises(MultipleFound):
            await query.one()
        with self.assertRaises(NotFound):
            await query.where(User.score > 100).one()

    async def test_tuples(self) -> None:
        rows = await self.db.select(User.name, User.score, User.admin).order_by(User.id)
        self.assertEqual(rows, [("gecko", 5, False), ("zed", 2, False), ("Ann", 9, True)])

    async def test_aggregates(self) -> None:
        self.assertEqual(await self.db.select(User).count(), 3)
        self.assertEqual(await self.db.select(fn.count(User.bio)).one(), 1)
        self.assertEqual(
            await self.db.select(fn.sum(User.score), fn.max(User.score), fn.min(User.name)).one(), (16, 9, "Ann")
        )
        self.assertAlmostEqual(await self.db.select(fn.avg(User.score)).one() or 0, 16 / 3)
        empty = self.db.select(fn.max(User.score)).where(User.score > 100)
        self.assertIsNone(await empty.one())
        self.assertEqual(await self.db.select(fn.coalesce(fn.max(User.score), 0)).where(User.score > 100).one(), 0)
        self.assertEqual(await self.db.select(fn.count(User.admin, distinct=True)).one(), 2)

    async def test_group_by(self) -> None:
        await self.users("ben", "cid", score=2)
        query = self.db.select(User.score, fn.count()).group_by(User.score).having(fn.count() > 1)
        self.assertEqual(await query, [(2, 3)])
        self.assertEqual(await self.db.select(User.score).distinct().order_by(User.score), [2, 5, 9])

    async def test_text_functions(self) -> None:
        query = self.db.select(fn.lower(User.name), fn.upper(User.name), fn.length(User.name), fn.upper(User.bio))
        self.assertEqual(await query.where(User.id == self.zed.id).one(), ("zed", "ZED", 3, "HI"))

    async def test_dates_compare_and_decode(self) -> None:
        start = datetime(2024, 10, 27, 9, 0)
        for day in range(3):
            await self.db.add(Post(author=self.gecko.id, title=f"day {day}", published=start + timedelta(days=day)))
        later = self.db.select(Post.title).where(Post.published > start).order_by(Post.published)
        self.assertEqual(await later, ["day 1", "day 2"])
        self.assertEqual(await self.db.select(fn.max(Post.published)).one(), start + timedelta(days=2))
        await self.db.update(User).set(User.born, date(1999, 12, 31)).where(User.id == self.zed.id)
        self.assertEqual(await self.db.select(User.born).where(User.id == self.zed.id).one(), date(1999, 12, 31))

    async def test_joins(self) -> None:
        await self.db.add(Post(author=self.zed.id, title="Hello"))
        rows = await self.db.select(Post.title, User.name).join(User, Post.author == User.id)
        self.assertEqual(rows, [("Hello", "zed")])
        posts = await self.db.select(Post).join(User, Post.author == User.id).where(User.name == "zed")
        self.assertEqual([post.title for post in posts], ["Hello"])
        counts = (
            self.db.select(User.name, fn.count(Post.id))
            .left_join(Post, Post.author == User.id)
            .group_by(User.id)
            .order_by(User.id)
        )
        self.assertEqual(await counts, [("gecko", 0), ("zed", 1), ("Ann", 0)])

    async def test_raw(self) -> None:
        query = self.db.select(fn.raw("? || ?", "a", "b"), User.name).where(fn.raw("length(name) = ?", 3))
        self.assertEqual(await query.order_by(User.id), [("ab", "zed"), ("ab", "Ann")])

    async def test_values_are_parameters(self) -> None:
        name = "x'); DROP TABLE users; --"
        await self.db.add(User(name=name))
        self.assertEqual(await self.names(User.name == name), [name])
        self.assertEqual(await self.db.select(User).count(), 4)

    async def test_nothing_to_select_from(self) -> None:
        with self.assertRaisesRegex(ValueError, "nothing to select from"):
            await self.db.select(fn.count())
        with self.assertRaisesRegex(TypeError, "not both"):
            self.db.select(User, User.name)  # pyright: ignore[reportCallIssue, reportArgumentType]


class UpdateDeleteTest(DatabaseTest):
    async def test_update(self) -> None:
        a, b = await self.users("a", "b", score=1)
        query = self.db.update(User).set(User.score, User.score + 10).set(User.bio, "bumped").where(User.id == a.id)
        self.assertEqual(await query, 1)
        self.assertEqual(await self.db.select(User.score, User.bio).order_by(User.id), [(11, "bumped"), (1, None)])
        self.assertEqual(await self.db.update(User).set(User.admin, True), 2)
        self.assertEqual(await self.db.select(User).where(User.admin).count(), 2)
        self.assertEqual(
            query.sql(),
            (
                'UPDATE "users" SET "score" = ("users"."score" + ?), "bio" = ? WHERE ("users"."id" = ?)',
                [10, "bumped", a.id],
            ),
        )
        self.assertNotEqual(b.id, a.id)

    async def test_setting_a_column_twice_keeps_the_last(self) -> None:
        query = self.db.update(User).set(User.score, 1).set(User.score, 2)
        self.assertEqual(query.sql(), ('UPDATE "users" SET "score" = ?', [2]))

    async def test_update_mistakes(self) -> None:
        with self.assertRaisesRegex(ValueError, "isn't a column of User"):
            self.db.update(User).set(Post.title, "x")
        with self.assertRaisesRegex(ValueError, "nothing to update"):
            await self.db.update(User).where(User.id == 1)

    async def test_delete(self) -> None:
        await self.users("a", "b", "c")
        self.assertEqual(await self.db.delete(User).where(User.name.in_(["a", "c"])), 2)
        self.assertEqual(await self.db.select(User.name), ["b"])
        self.assertEqual(await self.db.delete(User), 1)


class CheckedValuesTest(DatabaseTest):
    async def test_values_are_checked_against_columns(self) -> None:
        later = datetime(2000, 1, 1, 12, 30)
        with self.assertRaisesRegex(TypeError, "User.born holds date values, not datetime"):
            await self.db.add(User(name="a", born=later))
        with self.assertRaisesRegex(TypeError, "User.born holds date values, not datetime"):
            self.db.update(User).set(User.born, later)
        with self.assertRaisesRegex(TypeError, "User.born holds date values, not datetime"):
            _ = User.born == later
        with self.assertRaisesRegex(TypeError, "User.score holds int values, not str"):
            User.score.in_(["1"])  # pyright: ignore[reportArgumentType]
        with self.assertRaisesRegex(TypeError, "User.name can't be None"):
            self.db.update(User).set(User.name, None)  # pyright: ignore[reportArgumentType]
        user = await self.db.add(User(name="a"))
        user.name = None  # pyright: ignore[reportAttributeAccessIssue]
        with self.assertRaisesRegex(TypeError, "User.name can't be None"):
            await self.db.save(user)
        self.assertEqual(await self.db.select(User.name), ["a"])

    async def test_ints_go_where_floats_do(self) -> None:
        (user,) = await self.users("a")
        post = await self.db.add(Post(author=user.id, title="t", rating=4))
        self.assertEqual(
            await self.db.select(Post.rating * 2 + User.score).join(User, Post.author == User.id).one(), 8.0
        )
        self.assertEqual((await self.db.get(Post, post.id) or post).rating, 4.0)

    async def test_aware_datetimes_are_stored_in_utc(self) -> None:
        from datetime import UTC, timezone

        (user,) = await self.users("a")
        paris = datetime(2024, 6, 1, 10, 0, tzinfo=timezone(timedelta(hours=2)))  # 08:00 UTC
        london = datetime(2024, 6, 1, 9, 0, tzinfo=UTC)
        await self.db.add_all(
            [
                Post(author=user.id, title="london", published=london),
                Post(author=user.id, title="paris", published=paris),
            ]
        )
        self.assertEqual(await self.db.select(Post.title).order_by(Post.published), ["paris", "london"])
        early = (
            await self.db.select(Post.published).where(Post.published < datetime(2024, 6, 1, 8, 30, tzinfo=UTC)).one()
        )
        self.assertEqual(early, paris)
        self.assertEqual(early.tzinfo if early else None, UTC)

    async def test_count_finds_its_table_in_the_conditions(self) -> None:
        await self.users("a", "b", "c", score=4)
        self.assertEqual(await self.db.select(fn.count()).where(User.score > 3).one(), 3)

    async def test_nullable_foreign_keys_and_left_joins(self) -> None:
        class Comment(Model):
            id: Col[int] = primary_key()
            author: Col[int | None] = foreign(User.id, on_delete="set null")
            text: Col[str]

        await self.db.create_tables(Comment)
        (user,) = await self.users("a")
        await self.db.add_all([Comment(author=user.id, text="mine"), Comment(author=None, text="anon")])
        rows = (
            await self.db.select(Comment.text, User.name)
            .left_join(User, Comment.author == User.id)
            .order_by(Comment.id)
        )
        self.assertEqual(rows, [("mine", "a"), ("anon", None)])
        await self.db.remove(user)
        self.assertEqual(await self.db.select(Comment.author), [None, None])
