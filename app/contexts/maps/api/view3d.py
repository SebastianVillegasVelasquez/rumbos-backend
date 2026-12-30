"""The 3D scenes the backend knows about (a code registry, see `maps.domain.view3d`)."""

from fastapi import APIRouter, Depends

from app.contexts.access.api.dependencies import editor_route
from app.contexts.maps.domain.view3d import scenes
from app.contexts.maps.domain.view3d.bindings import Scene, SceneList

router = APIRouter(
    prefix="/view3d", tags=["view3d"], dependencies=[Depends(editor_route)]
)


@router.get("/scenes", response_model=SceneList)
async def list_scenes() -> SceneList:
    return SceneList(
        items=[
            Scene(id=scene, zone_count=scenes.SCENES[scene])
            for scene in scenes.known_scenes()
        ]
    )
