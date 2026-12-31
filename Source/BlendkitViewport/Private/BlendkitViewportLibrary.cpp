#include "BlendkitViewportLibrary.h"
#include "BlendkitPreviewMeshComponent.h"

#include "Editor.h"
#include "EditorViewportClient.h"
#include "Engine/Engine.h"
#include "Engine/Canvas.h"
#include "Engine/World.h"
#include "CanvasItem.h"
#include "Application/ThrottleManager.h"
#include "Debug/DebugDrawService.h"
#include "LevelEditorViewport.h"
#include "SceneView.h"
#include "UnrealClient.h"
#include "CollisionQueryParams.h"
#include "Components/PrimitiveComponent.h"
#include "Materials/MaterialInterface.h"
#include "ScopedTransaction.h"
#include "AssetRegistry/AssetRegistryModule.h"
#include "EditorFramework/AssetImportData.h"
#include "Engine/TextureCube.h"
#include "ImageCore.h"
#include "ImageUtils.h"
#include "Misc/PackageName.h"
#include "UObject/Package.h"

namespace
{
	struct FBlendkitDebugTextState
	{
		bool bEnabled = false;
		FVector WorldLocation = FVector::ZeroVector;
		FString Text;
		FLinearColor Color = FLinearColor::White;
	};

	FBlendkitDebugTextState GDebugTextState;
	bool GDebugTextServiceRegistered = false;
	bool GPlacementRealtimeActive = false;

	// Real render cadence, sampled once per engine frame inside the per-render
	// debug-draw callback (see GetLastRenderDelta).
	double GLastRenderTime = 0.0;
	float GLastRenderDelta = 0.0f;
	uint64 GLastRenderFrame = 0;

	const FText& PlacementRealtimeOverrideName()
	{
		static const FText Name = FText::FromString(TEXT("BlendkitPlacement"));
		return Name;
	}

	// UDebugDrawService::Draw is called from FEditorViewportClient::Draw for
	// every level viewport (editor AND PIE) each frame, unlike
	// ::DrawDebugString (which only iterates World->GetPlayerControllerIterator
	// and is therefore a no-op with no PlayerController/HUD, i.e. outside PIE).
	void DrawBlendkitDebugText(UCanvas* Canvas, APlayerController*)
	{
		// This callback runs from FEditorViewportClient::Draw, i.e. once per
		// actual viewport render. Sample the frame delta here (guarded by the
		// engine frame counter so multiple viewports in one frame don't collapse
		// it to ~0) so Python can size debug-line lifetime to a real frame.
		if (GFrameCounter != GLastRenderFrame)
		{
			const double Now = FPlatformTime::Seconds();
			if (GLastRenderTime > 0.0)
			{
				GLastRenderDelta = static_cast<float>(Now - GLastRenderTime);
			}
			GLastRenderTime = Now;
			GLastRenderFrame = GFrameCounter;
		}

		if (!GDebugTextState.bEnabled || Canvas == nullptr || GDebugTextState.Text.IsEmpty())
		{
			return;
		}
		const FVector ScreenPos = Canvas->Project(GDebugTextState.WorldLocation);
		if (ScreenPos.X < 0.0 || ScreenPos.Y < 0.0 || ScreenPos.X > Canvas->ClipX || ScreenPos.Y > Canvas->ClipY)
		{
			return; // off-screen or behind the camera
		}
		FCanvasTextItem TextItem(FVector2D::ZeroVector, FText::FromString(GDebugTextState.Text), GEngine->GetSmallFont(), GDebugTextState.Color);
		TextItem.EnableShadow(FLinearColor::Black);
		TextItem.Scale = FVector2D(1.25f, 1.25f);
		Canvas->DrawItem(TextItem, ScreenPos.X, ScreenPos.Y);
	}

	// GetActiveViewport() is the last-*focused* viewport, not necessarily the
	// one currently under the cursor - during a drag the OS focus is on the
	// external Qt asset-bar window, so that heuristic picks the wrong (or a
	// stale) viewport. Scan all level viewports and use whichever one's
	// client-space mouse position is actually within its own bounds.
	FEditorViewportClient* FindHoveredLevelViewport(FIntPoint& OutMousePos)
	{
		if (GEditor == nullptr)
		{
			return nullptr;
		}
		for (FEditorViewportClient* Client : GEditor->GetLevelViewportClients())
		{
			if (Client == nullptr || Client->Viewport == nullptr)
			{
				continue;
			}
			FIntPoint Pos;
			Client->Viewport->GetMousePos(Pos); // UE 5.8: void - just fills Pos.
			const FIntPoint Size = Client->Viewport->GetSizeXY();
			if (Pos.X >= 0 && Pos.Y >= 0 && Pos.X < Size.X && Pos.Y < Size.Y)
			{
				OutMousePos = Pos;
				return Client;
			}
		}
		return nullptr;
	}
}

void UBlendkitViewportLibrary::GetMouseWorldRay(bool& bValid, FVector& RayStart, FVector& RayEnd)
{
	bValid = false;

	FIntPoint MousePos = FIntPoint::ZeroValue;
	FEditorViewportClient* ViewportClient = FindHoveredLevelViewport(MousePos);
	if (ViewportClient == nullptr || ViewportClient->Viewport == nullptr)
	{
		return;
	}
	FViewport* Viewport = ViewportClient->Viewport;

	FSceneViewFamilyContext ViewFamily(
		FSceneViewFamily::ConstructionValues(Viewport, ViewportClient->GetScene(), ViewportClient->EngineShowFlags)
			.SetRealtimeUpdate(ViewportClient->IsRealtime()));
	FSceneView* View = ViewportClient->CalcSceneView(&ViewFamily);
	if (View == nullptr)
	{
		return;
	}

	FVector Origin;
	FVector Direction;
	View->DeprojectFVector2D(FVector2D(MousePos.X, MousePos.Y), Origin, Direction);

	RayStart = Origin;
	RayEnd = Origin + Direction * 1000000.0; // 10 km, comfortably past any level
	bValid = true;
}

void UBlendkitViewportLibrary::TracePlacementRay(const FVector& RayStart, const FVector& RayEnd, bool& bHit, FVector& HitLocation, FVector& HitNormal)
{
	bHit = false;
	HitLocation = FVector::ZeroVector;
	HitNormal = FVector::UpVector;
	FHitResult Hit;
	if (GEditor == nullptr)
	{
		return;
	}

	UWorld* World = GEditor->GetEditorWorldContext().World();
	if (World == nullptr)
	{
		return;
	}

	const FCollisionObjectQueryParams ObjectTypes(FCollisionObjectQueryParams::AllObjects);
	const FCollisionQueryParams QueryParams(SCENE_QUERY_STAT(BlendkitPlacement), true);
	bHit = World->LineTraceSingleByObjectType(Hit, RayStart, RayEnd, ObjectTypes, QueryParams);
	if (bHit)
	{
		HitLocation = Hit.ImpactPoint;
		HitNormal = Hit.ImpactNormal;
	}
}

void UBlendkitViewportLibrary::TraceMaterialTarget(const FVector& RayStart, const FVector& RayEnd, bool& bHit, FVector& HitLocation, FVector& HitNormal, UPrimitiveComponent*& Component, int32& MaterialIndex)
{
	bHit = false;
	HitLocation = FVector::ZeroVector;
	HitNormal = FVector::UpVector;
	Component = nullptr;
	MaterialIndex = INDEX_NONE;
	UWorld* World = GEditor ? GEditor->GetEditorWorldContext().World() : nullptr;
	if (World == nullptr)
	{
		return;
	}

	FCollisionQueryParams QueryParams(SCENE_QUERY_STAT(BlendkitMaterialTarget), true);
	QueryParams.bReturnFaceIndex = true;
	FHitResult Hit;
	bHit = World->LineTraceSingleByObjectType(Hit, RayStart, RayEnd, FCollisionObjectQueryParams(FCollisionObjectQueryParams::AllObjects), QueryParams);
	if (!bHit)
	{
		return;
	}
	HitLocation = Hit.ImpactPoint;
	HitNormal = Hit.ImpactNormal;
	UPrimitiveComponent* Primitive = Hit.GetComponent();
	if (Primitive == nullptr || Primitive->GetNumMaterials() == 0)
	{
		return;
	}
	Component = Primitive;
	if (Primitive->GetNumMaterials() == 1)
	{
		MaterialIndex = 0;
		return;
	}
	int32 SectionIndex = INDEX_NONE;
	if (Hit.FaceIndex != INDEX_NONE)
	{
		// The section's material identifies the slot; the first slot using it wins.
		if (UMaterialInterface* HitMaterial = Primitive->GetMaterialFromCollisionFaceIndex(Hit.FaceIndex, SectionIndex))
		{
			for (int32 Slot = 0; Slot < Primitive->GetNumMaterials(); ++Slot)
			{
				if (Primitive->GetMaterial(Slot) == HitMaterial)
				{
					MaterialIndex = Slot;
					break;
				}
			}
		}
	}
}

void UBlendkitViewportLibrary::AssignMaterialToComponent(UPrimitiveComponent* Component, UMaterialInterface* Material, int32 SlotIndex, bool& bAssigned)
{
	bAssigned = false;
	if (Component == nullptr || Material == nullptr || Component->GetNumMaterials() == 0)
	{
		return;
	}
	const FScopedTransaction Transaction(NSLOCTEXT("Blendkit", "AssignMaterial", "Assign BlendKit Material"));
	Component->Modify();
	const int32 First = SlotIndex >= 0 ? SlotIndex : 0;
	const int32 Last = SlotIndex >= 0 ? FMath::Min(SlotIndex, Component->GetNumMaterials() - 1) : Component->GetNumMaterials() - 1;
	for (int32 Slot = First; Slot <= Last; ++Slot)
	{
		Component->SetMaterial(Slot, Material);
		bAssigned = true;
	}
	if (AActor* Owner = Component->GetOwner())
	{
		Owner->MarkPackageDirty();
	}
}

void UBlendkitViewportLibrary::GetWorldUnitsPerPixel(bool& bValid, const FVector& WorldLocation, float& OutUnitsPerPixel)
{
	bValid = false;
	OutUnitsPerPixel = 1.0f;

	FIntPoint MousePos = FIntPoint::ZeroValue;
	FEditorViewportClient* ViewportClient = FindHoveredLevelViewport(MousePos);
	if (ViewportClient == nullptr || ViewportClient->Viewport == nullptr)
	{
		return;
	}
	FViewport* Viewport = ViewportClient->Viewport;

	FSceneViewFamilyContext ViewFamily(
		FSceneViewFamily::ConstructionValues(Viewport, ViewportClient->GetScene(), ViewportClient->EngineShowFlags)
			.SetRealtimeUpdate(ViewportClient->IsRealtime()));
	FSceneView* View = ViewportClient->CalcSceneView(&ViewFamily);
	if (View == nullptr)
	{
		return;
	}

	// Project WorldLocation and a 1-unit offset along the camera's right
	// vector; the on-screen pixel distance between them is pixels-per-cm at
	// that depth, which we invert to get the desired cm-per-pixel.
	const FVector RightVector = ViewportClient->GetViewRotation().RotateVector(FVector::RightVector);
	const FVector4 ScreenA = View->WorldToScreen(WorldLocation);
	const FVector4 ScreenB = View->WorldToScreen(WorldLocation + RightVector);
	FVector2D PixelA;
	FVector2D PixelB;
	if (!View->ScreenToPixel(ScreenA, PixelA) || !View->ScreenToPixel(ScreenB, PixelB))
	{
		return;
	}

	const float PixelsPerUnit = FVector2D::Distance(PixelA, PixelB);
	if (PixelsPerUnit > KINDA_SMALL_NUMBER)
	{
		OutUnitsPerPixel = 1.0f / PixelsPerUnit;
	}
	bValid = true;
}

void UBlendkitViewportLibrary::ShowPlacementPreview(UObject* WorldContextObject, const TArray<FVector>& Verts, const FLinearColor& Color, float BottomZ, float TopZ, const TArray<FVector>& LinePoints, const TArray<FLinearColor>& LineColors, const TArray<float>& LineWidths, const FVector& Location, const FVector& AxisX, const FVector& AxisY, const FVector& AxisZ)
{
	UWorld* World = GEngine ? GEngine->GetWorldFromContextObject(WorldContextObject, EGetWorldErrorMode::ReturnNull) : nullptr;
	const int32 NumLines = FMath::Min3(LinePoints.Num() / 2, LineColors.Num(), LineWidths.Num());
	TArray<FBlendkitPreviewLine> Lines;
	Lines.Reserve(NumLines);
	for (int32 Index = 0; Index < NumLines; ++Index)
	{
		Lines.Add({LinePoints[2 * Index], LinePoints[2 * Index + 1], LineColors[Index], LineWidths[Index]});
	}
	UBlendkitPreviewMeshComponent::Show(World, Verts, Color, BottomZ, TopZ, Lines, FTransform(AxisX, AxisY, AxisZ, Location));
}

void UBlendkitViewportLibrary::MovePlacementPreview(UObject* WorldContextObject, const FVector& Location, const FVector& AxisX, const FVector& AxisY, const FVector& AxisZ, bool& bMoved)
{
	UWorld* World = GEngine ? GEngine->GetWorldFromContextObject(WorldContextObject, EGetWorldErrorMode::ReturnNull) : nullptr;
	bMoved = UBlendkitPreviewMeshComponent::Move(World, FTransform(AxisX, AxisY, AxisZ, Location));
}

void UBlendkitViewportLibrary::HidePlacementPreview()
{
	UBlendkitPreviewMeshComponent::Hide();
}

void UBlendkitViewportLibrary::DrawDebugTextWorld(bool bEnabled, const FVector& WorldLocation, const FString& Text, const FLinearColor& Color)
{
	if (!GDebugTextServiceRegistered)
	{
		// "Game" (the category originally used here) gates on the "is this a
		// game viewport" show flag, which is OFF in the plain editor level
		// viewport by design - registering under it never actually broadcasts
		// there, which was the bug ("no text" even though this function was
		// definitely being called). "StaticMeshes" is on in effectively every
		// real viewing session (turning it off would hide the whole level),
		// in both the editor viewport and PIE.
		UDebugDrawService::Register(TEXT("StaticMeshes"), FDebugDrawDelegate::CreateStatic(&DrawBlendkitDebugText));
		GDebugTextServiceRegistered = true;
	}
	GDebugTextState.bEnabled = bEnabled;
	GDebugTextState.WorldLocation = WorldLocation;
	GDebugTextState.Text = Text;
	GDebugTextState.Color = Color;
}

void UBlendkitViewportLibrary::SetPlacementRealtimeOverride(bool bEnabled)
{
	if (GEditor == nullptr || bEnabled == GPlacementRealtimeActive)
	{
		return;
	}
	// Slate throttles (suspends) editor viewport realtime updates while the
	// user interacts with a Slate widget - so while dragging over the asset-bar
	// panel the level viewport stops rendering entirely and the preview lines
	// only appear once the mouse is released. Exempt our drag from throttling
	// (ref-counted) so the viewport keeps ticking/drawing throughout.
	FSlateThrottleManager::Get().DisableThrottle(bEnabled);
	for (FEditorViewportClient* Client : GEditor->GetLevelViewportClients())
	{
		if (Client == nullptr)
		{
			continue;
		}
		if (bEnabled)
		{
			Client->AddRealtimeOverride(true, PlacementRealtimeOverrideName());
		}
		else
		{
			Client->RemoveRealtimeOverride(PlacementRealtimeOverrideName(), /*bCheckMissingOverride=*/false);
		}
	}
	GPlacementRealtimeActive = bEnabled;
	if (!bEnabled)
	{
		// Without realtime nothing ticks the preview's lifetime down.
		UBlendkitPreviewMeshComponent::Hide();
	}
}

float UBlendkitViewportLibrary::GetLastRenderDelta()
{
	return GLastRenderDelta;
}

UTextureCube* UBlendkitViewportLibrary::ImportHdriCubemap(const FString& Filename, const FString& PackageName)
{
	if (!FPackageName::IsValidLongPackageName(PackageName) || !PackageName.StartsWith(TEXT("/Game/")))
	{
		UE_LOG(LogTemp, Error, TEXT("Blendkit: invalid HDRI package path: %s"), *PackageName);
		return nullptr;
	}
	FImage Image;
	if (!FImageUtils::LoadImage(*Filename, Image))
	{
		UE_LOG(LogTemp, Error, TEXT("Blendkit: could not decode HDR/EXR image: %s"), *Filename);
		return nullptr;
	}
	if (Image.NumSlices != 1 || Image.SizeX != 2 * Image.SizeY || Image.SizeY <= 0)
	{
		UE_LOG(LogTemp, Error, TEXT("Blendkit: expected a 2:1 equirectangular 360 image: %s"), *Filename);
		return nullptr;
	}
	Image.ChangeFormat(ERawImageFormat::RGBA16F, EGammaSpace::Linear);
	UPackage* Package = CreatePackage(*PackageName);
	const FName AssetName(*FPackageName::GetLongPackageAssetName(PackageName));
	if (FindObject<UObject>(Package, *AssetName.ToString()))
	{
		UE_LOG(LogTemp, Error, TEXT("Blendkit: HDRI asset already exists: %s"), *PackageName);
		return nullptr;
	}
	UTextureCube* Texture = NewObject<UTextureCube>(Package, AssetName, RF_Public | RF_Standalone | RF_Transactional);
	// One source slice is Unreal's long-lat representation, not a six-face source image.
	Texture->Source.Init(Image.SizeX, Image.SizeY, 1, 1, TSF_RGBA16F, Image.RawData.GetData());
	Texture->SRGB = false;
	Texture->CompressionSettings = TC_HDR;
	Texture->AssetImportData->Update(Filename);
	Texture->PostEditChange();
	FAssetRegistryModule::AssetCreated(Texture);
	Texture->MarkPackageDirty();
	return Texture;
}
