"""Tests for the API wiring stage (`psd2ui api` / `verify-api`): schema resolution, cache-effect inference, TODO
matching, client code per stack, payload validation. No network, no browser."""

import json

import pytest

from psd2ui import api, apiverify
from psd2ui import apischema as S

REF = "#/components/schemas/"


def obj(props: dict, required=None, title=None) -> dict:
    return {"type": "object", "properties": props, "required": list(props) if required is None else required,
            **({"title": title} if title else {})}


INT, STR = {"type": "integer"}, {"type": "string"}


def resp(schema: dict) -> dict:
    return {"responses": {"200": {"description": "ok", "content": {"application/json": {"schema": schema}}}}}


def body(schema: dict) -> dict:
    return {"requestBody": {"required": True, "content": {"application/json": {"schema": schema}}}}


# a reduced copy of the birthday event schema (the shapes the inference rules are about)
DOC = {
    "openapi": "3.1.1", "servers": [{"url": "/api/app"}],
    "components": {"schemas": {
        "Reward": obj({"id": INT, "name": {"anyOf": [STR, {"type": "null"}]}}, title="SpinReward"),
        "State": obj({"uid": STR, "spins": INT, "spuns": INT, "claimedStreakIds": {"type": "array", "items": INT},
                      "currentStreak": INT}, title="State"),
        "MissionState": obj({"spins": INT, "currentStreak": INT}, title="MissionState"),
        "P1State": obj({"claimedPhase1MilestoneIds": {"type": "array", "items": INT},
                        "userProgress": obj({"spuns": INT})}),
        "P1Claim": obj({"phase1MilestoneId": INT, "rewardIds": {"type": "array", "items": INT}}),
        "Item": obj({"id": INT, "count": INT}, title="Item"),
        "Node": obj({"id": INT, "children": {"type": "array", "items": {"$ref": REF + "Node"}}}),
    }},
    "paths": {
        "/me/state": {"get": {"operationId": "getState", "tags": ["me"], **resp({"$ref": REF + "State"})}},
        "/me/update-mission": {"post": {"tags": ["me"], **resp({"$ref": REF + "MissionState"})}},
        "/spin": {"post": {"operationId": "spin", "tags": ["spin"], **resp({"$ref": REF + "Reward"})}},
        "/streak/{id}": {"post": {"tags": ["streak"], "parameters": [{"name": "id", "in": "path", "required": True,
                                                                       "schema": INT}],
                                  **resp(obj({"spins": INT, "rewards": {"type": "array",
                                                                        "items": {"$ref": REF + "Reward"}}}))}},
        "/config": {"get": {"tags": ["config"], **resp(obj({
            "streaks": {"type": "array", "items": obj({"id": INT, "streak": INT})},
            "phase1Milestones": {"type": "array", "items": obj({"id": INT, "userRequire": INT})},
            "rewards": {"type": "array", "items": obj({"id": INT, "poolType": {"type": "string",
                                                                                "enum": ["normal", "premium"]}})}}))}},
        "/phase1-milestone": {"get": {"tags": ["p1"], **resp({"$ref": REF + "P1State"})}},
        "/phase1-milestone/claim": {"post": {"tags": ["p1"], **body(obj({"phase1MilestoneId": INT})),
                                             **resp({"$ref": REF + "P1Claim"})}},
        "/history/reward": {"get": {"parameters": [{"name": "limit", "in": "query", "required": True,
                                                    "schema": {"type": "integer", "default": 1}}],
                                    **resp(obj({"items": {"type": "array", "items": obj({
                                        "name": STR, "sourceType": {"type": "string",
                                                                    "enum": ["spin", "streak", "phase1_milestone"]}})},
                                        "nextCursor": {"anyOf": [STR, {"type": "null"}]}}))}},
        "/items": {"get": {**resp(obj({"items": {"type": "array", "items": {"$ref": REF + "Item"}}}))}},
        "/items/use": {"post": {**resp({"$ref": REF + "Item"})}},
        "/items/reset": {"post": {**resp(obj({"items": {"type": "array", "items": {"$ref": REF + "Item"}},
                                              "total": INT}))}},
        "/tree": {"get": {**resp({"$ref": REF + "Node"})}},
    },
}


@pytest.fixture(scope="module")
def eps():
    return S.endpoints(DOC)


@pytest.fixture(scope="module")
def eff(eps):
    return api.effects(eps)


def by_get(entries: list, get: str) -> list:
    return [e for e in entries if e["get"] == get]


# ------------------------------------------------------------------ schema resolution

def test_refs_are_inlined_with_their_name_and_null_unions_become_nullable(eps):
    ep = next(e for e in eps if e["id"] == "POST /spin")
    assert ep["_response"]["x-ref"] == "Reward" and ep["response"]["ref"] == "SpinReward (Reward)"
    name = next(r for r in ep["response"]["fields"] if r["path"] == "name")
    assert name["nullable"] and name["type"] == "string | null"
    rows = {r["path"]: r for r in next(e for e in eps if e["id"] == "POST /streak/{id}")["response"]["fields"]}
    assert rows["rewards"]["item_ref"] == "Reward" and rows["rewards"]["id_key"] == "id"
    assert "rewards[].name" in rows


def test_recursive_ref_stops_at_the_cycle(eps):
    tree = next(e for e in eps if e["id"] == "GET /tree")["_response"]
    assert tree["properties"]["children"]["items"] == {"x-ref": "Node", "x-cycle": True}


def test_base_path_from_relative_or_absolute_server():
    assert S.base_path({"servers": [{"url": "/api/app/"}]}) == "/api/app"
    assert S.base_path({"servers": [{"url": "https://h.example/api/app"}]}) == "/api/app"
    assert S.base_path({}) == ""


# ------------------------------------------------------------------ mutation effects

def test_returned_item_is_upserted_into_the_get_list_by_id(eff):
    # POST /items/use returns an Item; GET /items lists Items by id -> upsert
    ups = by_get(eff["POST /items/use"]["set"], "GET /items")
    assert ups and ups[0]["kind"] == "upsert" and ups[0]["target"] == "items" and ups[0]["id_key"] == "id"
    assert "old.items.some((x) => x.id === data.id)" in api.effect_code(
        ups[0], "upsert", {"_qc": "qc", "key": "K", "type": "T"})


def test_replace_when_the_response_is_the_get_schema():
    doc = {"paths": {"/me": {"get": resp({"$ref": REF + "S"})}, "/me/x": {"post": resp({"$ref": REF + "S"})}},
           "components": {"schemas": {"S": obj({"a": INT})}}}
    e = api.effects(S.endpoints(doc))["POST /me/x"]
    assert e["set"] == [{"get": "GET /me", "kind": "replace"}] and not e["invalidate"]


def test_list_in_response_upserts_many_and_is_not_also_merged(eff):
    sets = by_get(eff["POST /items/reset"]["set"], "GET /items")
    assert [(s["kind"], s["source"], s["many"]) for s in sets] == [("upsert", "data.items", True)]


def test_field_merge_lists_the_fields_left_uncovered(eff):
    m = eff["POST /me/update-mission"]
    merge = by_get(m["set"], "GET /me/state")[0]
    assert merge["kind"] == "merge" and merge["fields"] == ["spins", "currentStreak"]
    assert merge["not_returned"] == ["uid", "spuns", "claimedStreakIds"]
    assert not by_get(m["invalidate"], "GET /me/state")  # nothing named after 'mission' -> assumed unchanged


def test_response_without_the_counter_invalidates_the_counter_owner(eff):
    m = eff["POST /spin"]
    assert not m["set"]
    st = by_get(m["invalidate"], "GET /me/state")[0]
    assert st["fields"] == ["spins"]  # 'spins' is named after /spin; spuns / ids are not
    hist = by_get(m["invalidate"], "GET /history/reward")[0]
    assert "sourceType 'spin'" in hist["reasons"][0]  # reward response + enum value naming the action


def test_merge_and_invalidate_for_what_the_request_id_changes(eff):
    m = eff["POST /streak/{id}"]
    assert by_get(m["set"], "GET /me/state")[0]["fields"] == ["spins"]
    inv = by_get(m["invalidate"], "GET /me/state")[0]
    assert "claimedStreakIds" in inv["fields"] and any("request path `id`" in r for r in inv["reasons"])
    assert m["id_sources"] == [{"param": "id", "where": "path", "get": "GET /config", "path": "streaks[].id"}]
    # /config holds the id source only: checked, never invalidated
    assert by_get(m["check"], "GET /config") and not by_get(m["invalidate"], "GET /config")


def test_id_returned_by_the_response_is_appended_to_the_claimed_list(eff):
    m = eff["POST /phase1-milestone/claim"]
    app = by_get(m["set"], "GET /phase1-milestone")[0]
    assert (app["kind"], app["target"], app["source"]) == ("append", "claimedPhase1MilestoneIds", "phase1MilestoneId")
    assert app["not_returned"] == ["userProgress"]
    assert not by_get(m["invalidate"], "GET /phase1-milestone")
    assert by_get(m["invalidate"], "GET /history/reward")
    assert m["id_sources"][0]["path"] == "phase1Milestones[].id"
    code = api.effect_code(app, "append", {"_qc": "queryClient", "key": "['get', '/phase1-milestone', {}]", "type": "T"})
    assert code == ("queryClient.setQueryData<T>(['get', '/phase1-milestone', {}], (old) => old && { ...old, "
                    "claimedPhase1MilestoneIds: [...old.claimedPhase1MilestoneIds, data.phase1MilestoneId] })")


# ------------------------------------------------------------------ TODO matching

@pytest.mark.parametrize("text, endpoint, path", [
    ("user spin balance", "GET /me/state", "spins"),
    ("config_Streak + user streak progress", "GET /config", "streaks"),
    ("history list (item, source, time)", "GET /history/reward", None),
])
def test_todo_matches_the_endpoint_field(eps, text, endpoint, path):
    reads, _ = api.candidates(eps)
    top = api.score(api.todo_weights(text), reads)[0]
    assert top["endpoint"] == endpoint and (path is None or top["path"] == path)


def test_action_todo_matches_a_mutation(eps):
    t = [{"text": "claim milestone reward (milestone.id)", "action": True}]
    api.match_todos(t, eps, {})
    assert t[0]["matches"][0]["endpoint"] == "POST /phase1-milestone/claim"


def test_scan_todos_merges_repeated_markers_and_flags_actions(tmp_path):
    src = tmp_path / "src" / "pages"
    src.mkdir(parents=True)
    (src / "A.tsx").write_text("\n".join([
        "{/* TODO: replace with API: list pieces */}", "<i/>",
        "{/* TODO: replace with API: list pieces */}", "<i/>",
        "// TODO: replace with API: POST spin (server picks)", "const r = pick()"]), encoding="utf-8")
    todos = api.scan_todos(tmp_path, {})
    assert [(t["text"], t["lines"], t["action"]) for t in todos] == [
        ("list pieces", [1, 3], False), ("POST spin (server picks)", [5], True)]
    assert todos[1]["context"] == ["const r = pick()"]


# ------------------------------------------------------------------ stack code

ORQ = {"kind": "openapi-react-query", "api": "$api", "spec": "@/queryClient", "types_spec": "@/@types/openapi",
       "query_client": {"name": "queryClient", "spec": "@/queryClient"}}


def test_openapi_react_query_code(eps):
    hist = api.code(next(e for e in eps if e["id"] == "GET /history/reward"), ORQ)
    assert hist["read"] == "const { data } = $api.useQuery('get', '/history/reward', { params: { query: { limit } } })"
    assert hist["key"] == "['get', '/history/reward', { params: { query: { limit } } }]"
    assert hist["invalidate"] == "queryClient.invalidateQueries({ queryKey: ['get', '/history/reward'] })"
    st = api.code(next(e for e in eps if e["id"] == "GET /me/state"), ORQ)
    assert st["type"] == "components['schemas']['State']" and st["key"] == "['get', '/me/state', {}]"
    claim = api.code(next(e for e in eps if e["id"] == "POST /phase1-milestone/claim"), ORQ)
    assert claim["hook"] == "const { mutateAsync, isPending } = $api.useMutation('post', '/phase1-milestone/claim')"
    assert claim["call"] == "const data = await mutateAsync({ body: { phase1MilestoneId } })"
    streak = api.code(next(e for e in eps if e["id"] == "POST /streak/{id}"), ORQ)
    assert streak["call"] == "const data = await mutateAsync({ params: { path: { id } } })"


def hey_project(tmp_path):
    d = tmp_path / "src" / "client"
    (d / "@tanstack").mkdir(parents=True)
    (d / "sdk.gen.ts").write_text(
        "import x\n\nexport const getState = (options?: O) => (options?.client ?? client).get<R>({ url: '/me/state', "
        "...options });\n\nexport const claimStreakReward = (options: O) => (options.client ?? client).post<R>({\n"
        "    url: '/streak/{id}',\n    ...options\n});\n", encoding="utf-8")
    (d / "@tanstack" / "react-query.gen.ts").write_text(
        "export const getStateQueryKey = 1;\nexport const getStateOptions = 1;\n"
        "export const claimStreakRewardMutation = 1;\n", encoding="utf-8")
    (d / "types.gen.ts").write_text("export type GetStateResponse = {}\n", encoding="utf-8")
    (tmp_path / "package.json").write_text(json.dumps({"devDependencies": {"@hey-api/openapi-ts": "1"}}))
    (tmp_path / "src" / "queryClient.ts").write_text("export const queryClient = new QueryClient()\n")
    return api.detect_stack(tmp_path)


def test_hey_api_names_come_from_the_generated_client(tmp_path, eps):
    stack = hey_project(tmp_path)
    assert stack["kind"] == "hey-api" and stack["ops"][("POST", "/streak/{id}")] == "claimStreakReward"
    st = api.code(next(e for e in eps if e["id"] == "GET /me/state"), stack)
    assert (st["read"], st["key"], st["derived"]) == ("const { data } = useQuery(getStateOptions())",
                                                      "getStateQueryKey()", False)
    streak = api.code(next(e for e in eps if e["id"] == "POST /streak/{id}"), stack)
    assert streak["hook"] == "const { mutateAsync, isPending } = useMutation(claimStreakRewardMutation())"
    assert streak["call"] == "const data = await mutateAsync({ path: { id } })" and not streak["derived"]
    # not in the generated client: named the way @hey-api/openapi-ts names it, flagged as derived
    hist = api.code(next(e for e in eps if e["id"] == "GET /history/reward"), stack)
    assert hist["derived"] and hist["read"] == "const { data } = useQuery(getHistoryRewardOptions({ query: { limit } }))"
    assert hist["invalidate"] == "queryClient.invalidateQueries({ queryKey: [{ _id: 'getHistoryReward' }] })"


def test_schema_source_from_scripts_and_openapi_ts_config(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {
        "generate-openapi": "openapi-typescript https://h.example/api/app/schema.yaml -o src/@types/openapi.ts",
        "gen2": "openapi-ts -i src/@types/schema.yaml"}}))
    (tmp_path / ".env").write_text("VITE_APP_API_ENDPOINT = 'https://dev.example'\n")
    (tmp_path / "openapi-ts.config.ts").write_text("export default defineConfig({\n  input: env.VITE_APP_API_ENDPOINT "
                                                   "+ '/api/app/schema.yaml',\n  output: 'src/client'\n})")
    assert [s for s, _ in api.schema_candidates(tmp_path)] == [
        "https://h.example/api/app/schema.yaml", "https://dev.example/api/app/schema.yaml", "src/@types/schema.yaml"]


# ------------------------------------------------------------------ validation

def test_validate_reports_nulls_missing_extra_enum_and_types(eps):
    hist = next(e for e in eps if e["id"] == "GET /history/reward")["_response"]
    got = S.validate({"items": [{"name": None, "sourceType": "bogus", "x": 1}], "nextCursor": None, "more": 2}, hist)
    assert ("error", "items[0].name", "null but not nullable") in got
    assert any(k == "error" and p == "items[0].sourceType" for k, p, _ in got)
    assert ("extra", "items[0].x", "field not in the schema") in got and ("extra", "more", "field not in the schema") in got
    assert not any(p == "nextCursor" for _, p, _ in got)  # nullable via anyOf null
    assert S.validate({"items": []}, hist) == [("error", "nextCursor", "missing required field"),
                                               ("empty", "items", "empty array")]
    assert S.validate({"spins": "3"}, obj({"spins": INT}))[0][0] == "error"


def test_check_call_validates_params_body_and_response(eps):
    ok = {"method": "POST", "path": "/phase1-milestone/claim", "query": {}, "body": '{"phase1MilestoneId": 3}',
          "status": 200, "response": {"phase1MilestoneId": 3, "rewardIds": [1]}}
    apiverify.check_call(ok, eps)
    assert ok["endpoint"] == "POST /phase1-milestone/claim" and ok["problems"] == []
    bad = {"method": "POST", "path": "/phase1-milestone/claim", "query": {}, "body": '{"id": "3"}', "status": 400,
           "response": {"message": "bad"}}
    apiverify.check_call(bad, eps)
    msgs = {(p["path"], p["message"]) for p in bad["problems"]}
    assert ("body.phase1MilestoneId", "missing required field") in msgs and ("body.id", "field not in the schema") in msgs
    assert any(p == "status" for p, _ in msgs)
    q = {"method": "GET", "path": "/history/reward", "query": {"limit": "x"}, "status": 200, "response": None}
    apiverify.check_call(q, eps)
    assert [p["path"] for p in q["problems"]] == ["query.limit"]  # 'x' is not an integer; '5' would be coerced
    unknown = {"method": "GET", "path": "/nope", "query": {}, "status": 404, "response": None}
    apiverify.check_call(unknown, eps)
    assert unknown["endpoint"] is None and "unknown endpoint" in unknown["problems"][0]["message"]


def test_templated_paths_match_concrete_requests(eps):
    ep, params = S.match(eps, "POST", "/streak/7")
    assert ep["id"] == "POST /streak/{id}" and params == {"id": "7"}
    assert apiverify.call_matches({"method": "POST", "path": "/streak/7"}, "POST", "/streak/{id}")


def test_double_fetch_counts_identical_gets_only():
    calls = [{"method": "GET", "path": "/a", "query": {}}, {"method": "GET", "path": "/a", "query": {}},
             {"method": "GET", "path": "/a", "query": {"p": "2"}}, {"method": "POST", "path": "/a", "query": {}}]
    assert apiverify.double_fetches(calls) == [{"path": "/a", "query": {}, "times": 2}]


def test_actions_from_a_directory_of_route_files(tmp_path):
    import json
    from psd2ui import apiverify
    (tmp_path / "spin.json").write_text(json.dumps([{"click": "#a"}]))
    (tmp_path / "root.json").write_text(json.dumps([{"wait": 1}]))
    (tmp_path / "more.json").write_text(json.dumps({"/spin": [{"expect": "POST /spin"}]}))
    acts = apiverify.load_actions(tmp_path)
    assert acts["/"] == [{"wait": 1}]
    assert {"click": "#a"} in acts["/spin"] and {"expect": "POST /spin"} in acts["/spin"]
