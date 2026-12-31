#include "SBlendkitAssetBar.h"

#include "BlendkitBridge.h"

#include "Brushes/SlateRoundedBoxBrush.h"
#include "Framework/Docking/TabManager.h"
#include "Interfaces/IPluginManager.h"

#include "Framework/Application/SlateApplication.h"
#include "Framework/MultiBox/MultiBoxBuilder.h"
#include "IImageWrapper.h"
#include "IImageWrapperModule.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Modules/ModuleManager.h"
#include "Rendering/SlateRenderer.h"
#include "Styling/CoreStyle.h"
#include "HAL/PlatformApplicationMisc.h"
#include "Widgets/Images/SImage.h"
#include "Widgets/Input/SButton.h"
#include "Widgets/Input/SCheckBox.h"
#include "Widgets/Input/SComboBox.h"
#include "Widgets/Input/SComboButton.h"
#include "Widgets/Input/SEditableTextBox.h"
#include "Widgets/Input/SSpinBox.h"
#include "Widgets/Layout/SExpandableArea.h"
#include "Widgets/Input/SSearchBox.h"
#include "Widgets/Layout/SBox.h"
#include "Widgets/Layout/SBorder.h"
#include "Widgets/Layout/SScrollBox.h"
#include "Widgets/Layout/SSpacer.h"
#include "Widgets/SBoxPanel.h"
#include "Widgets/SOverlay.h"
#include "Widgets/Text/STextBlock.h"
#include "Widgets/Views/STableRow.h"

#define LOCTEXT_NAMESPACE "Blendkit"

namespace
{
	// Tiles follow the "Thumbnail size" setting: 2 px of frame around the image
	// and 22 px under it for the name, so the default 128 px gives 130 x 152.
	constexpr int32 DefaultThumbnailSize = 128;
	float TileWidthFor(int32 ThumbnailSize) { return FMath::Clamp(ThumbnailSize, 48, 256) + 2.f; }
	float TileHeightFor(int32 ThumbnailSize) { return TileWidthFor(ThumbnailSize) + 22.f; }
	// Curled top-left page corner of collection tiles, as in the Blender add-on:
	// its side (share of the thumbnail) and where the item count sits on the flap.
	constexpr float CollectionCornerSize = 0.46f;
	constexpr float CollectionCornerTextX = 0.2f;
	constexpr float CollectionCornerTextY = 0.21f;
	// Bookmark (top right) and padlock (bottom right) of a tile, as in the Blender add-on.
	// They shrink on small tiles so that both fit.
	float BadgeSizeFor(float TileWidth) { return FMath::Min(22.f, (TileWidth - 10.f) * 0.35f); }
	constexpr float BadgeMargin = 4.f;

	// Same palette as the Maya and Houdini panels, so the add-ons look like one product.
	FLinearColor Hex(const TCHAR* Value)
	{
		return FLinearColor::FromSRGBColor(FColor::FromHex(Value));
	}
	const FSlateBrush* WhiteBrush()
	{
		return FCoreStyle::Get().GetBrush("WhiteBrush");
	}
	const FSlateBrush* PillBrush(bool bChecked)
	{
		static const FSlateRoundedBoxBrush Off(FLinearColor::Transparent, 11.f, Hex(TEXT("555555")), 1.f);
		static const FSlateRoundedBoxBrush On(Hex(TEXT("0078d4")), 11.f, Hex(TEXT("0078d4")), 1.f);
		return bChecked ? &On : &Off;
	}
	FText AssetTypeLabel(const FString& Type)
	{
		if (Type == TEXT("model")) return LOCTEXT("TypeModels", "Models");
		if (Type == TEXT("material")) return LOCTEXT("TypeMaterials", "Materials");
		if (Type == TEXT("scene")) return LOCTEXT("TypeScenes", "Scenes");
		if (Type == TEXT("hdr")) return LOCTEXT("TypeHdris", "HDRIs");
		if (Type == TEXT("printable")) return LOCTEXT("TypePrintables", "Printables");
		if (Type == TEXT("collection")) return LOCTEXT("TypeCollections", "Collections");
		return FText::FromString(Type);
	}

	/** Decode a downloaded thumbnail (png/jpg) into a Slate brush. webp may not
	 *  decode on all engine versions — returns nullptr and the tile stays blank. */
	TSharedPtr<FSlateBrush> MakeImageBrush(const FString& Path)
	{
		if (Path.IsEmpty() || !FPaths::FileExists(Path))
		{
			return nullptr;
		}

		TArray<uint8> FileData;
		if (!FFileHelper::LoadFileToArray(FileData, *Path) || FileData.Num() == 0)
		{
			return nullptr;
		}

		IImageWrapperModule& Module = FModuleManager::LoadModuleChecked<IImageWrapperModule>(TEXT("ImageWrapper"));
		const EImageFormat Format = Module.DetectImageFormat(FileData.GetData(), FileData.Num());
		if (Format == EImageFormat::Invalid)
		{
			return nullptr;
		}

		TSharedPtr<IImageWrapper> Wrapper = Module.CreateImageWrapper(Format);
		if (!Wrapper.IsValid() || !Wrapper->SetCompressed(FileData.GetData(), FileData.Num()))
		{
			return nullptr;
		}

		TArray<uint8> Raw;
		if (!Wrapper->GetRaw(ERGBFormat::BGRA, 8, Raw))
		{
			return nullptr;
		}

		const int32 Width = Wrapper->GetWidth();
		const int32 Height = Wrapper->GetHeight();
		if (Width <= 0 || Height <= 0)
		{
			return nullptr;
		}

		const FName ResourceName(*Path);
		if (!FSlateApplication::Get().GetRenderer()->GenerateDynamicImageResource(ResourceName, Width, Height, Raw))
		{
			return nullptr;
		}

		return MakeShareable(new FSlateDynamicImageBrush(ResourceName, FVector2D(Width, Height)));
	}

	/** One of the plugin's icons, e.g. "locked.png"; loaded once. */
	const FSlateBrush* IconBrush(const FString& FileName)
	{
		static TMap<FString, TSharedPtr<FSlateBrush>> Brushes;
		TSharedPtr<FSlateBrush>& Brush = Brushes.FindOrAdd(FileName);
		if (!Brush.IsValid())
		{
			const TSharedPtr<IPlugin> Plugin = IPluginManager::Get().FindPlugin(TEXT("Blendkit"));
			if (Plugin.IsValid())
			{
				Brush = MakeImageBrush(FPaths::Combine(Plugin->GetContentDir(), TEXT("Python/bk_unreal/data/icons"), FileName));
			}
		}
		return Brush.Get();
	}
}

// ---------------------------------------------------------------------------
// Collections checklist
// ---------------------------------------------------------------------------

/** The user's collections; ticking one adds the asset to it, unticking removes it. */
class SBlendkitCollectionPicker : public SCompoundWidget
{
public:
	SLATE_BEGIN_ARGS(SBlendkitCollectionPicker) {}
		SLATE_ARGUMENT(FString, AssetId)
	SLATE_END_ARGS()

	void Construct(const FArguments& InArgs)
	{
		AssetId = InArgs._AssetId;

		ChildSlot
		[
			SNew(SBox)
			.WidthOverride(280.f)
			.Padding(8.f)
			[
				SNew(SVerticalBox)
				+ SVerticalBox::Slot()
				.AutoHeight()
				[
					SNew(SBox)
					.MaxDesiredHeight(320.f)
					[
						SAssignNew(Rows, SScrollBox)
					]
				]
				+ SVerticalBox::Slot()
				.AutoHeight()
				.Padding(0.f, 8.f, 0.f, 0.f)
				[
					SNew(SHorizontalBox)
					+ SHorizontalBox::Slot()
					.FillWidth(1.f)
					[
						SAssignNew(NewTitle, SEditableTextBox)
						.HintText(LOCTEXT("NewCollection", "New collection"))
						.OnTextCommitted_Lambda([this](const FText&, ETextCommit::Type CommitType)
						{
							if (CommitType == ETextCommit::OnEnter)
							{
								Create();
							}
						})
					]
					+ SHorizontalBox::Slot()
					.AutoWidth()
					.Padding(4.f, 0.f, 0.f, 0.f)
					[
						SNew(SButton)
						.Text(LOCTEXT("CreateCollection", "Create"))
						.ToolTipText(LOCTEXT("CreateCollectionTip", "Create a private collection with this asset in it"))
						.OnClicked_Lambda([this]()
						{
							Create();
							return FReply::Handled();
						})
					]
				]
				+ SVerticalBox::Slot()
				.AutoHeight()
				.Padding(0.f, 6.f, 0.f, 0.f)
				[
					SAssignNew(MessageText, STextBlock)
					.Text(LOCTEXT("LoadingCollections", "Loading your collections…"))
					.AutoWrapText(true)
				]
			]
		];

		if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
		{
			Bridge->OnCollectionsChanged.AddSP(this, &SBlendkitCollectionPicker::OnCollectionsChanged);
			Bridge->OnCollectionsRequested.Broadcast(AssetId);
		}
	}

private:
	void OnCollectionsChanged(const FString& ForAssetId, const TArray<FBlendkitCollectionEntry>& Entries, const FString& Message)
	{
		if (ForAssetId != AssetId)
		{
			return;
		}
		Rows->ClearChildren();
		for (const FBlendkitCollectionEntry& Entry : Entries)
		{
			const FString CollectionId = Entry.CollectionId;
			Rows->AddSlot()
			.Padding(0.f, 2.f)
			[
				SNew(SCheckBox)
				.IsChecked(Entry.bContains ? ECheckBoxState::Checked : ECheckBoxState::Unchecked)
				.OnCheckStateChanged_Lambda([this, CollectionId](ECheckBoxState State)
				{
					MessageText->SetText(LOCTEXT("SavingCollection", "Saving…"));
					if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
					{
						Bridge->OnCollectionToggled.Broadcast(AssetId, CollectionId, State == ECheckBoxState::Checked);
					}
				})
				[
					SNew(STextBlock)
					.Text(FText::FromString(FString::Printf(TEXT("%s  (%d)"), *Entry.Title, Entry.ItemCount)))
				]
			];
		}
		MessageText->SetText(FText::FromString(Message));
	}

	void Create()
	{
		const FString Title = NewTitle->GetText().ToString().TrimStartAndEnd();
		if (Title.IsEmpty())
		{
			MessageText->SetText(LOCTEXT("NameCollection", "Type a name for the new collection first."));
			return;
		}
		NewTitle->SetText(FText::GetEmpty());
		MessageText->SetText(LOCTEXT("SavingCollection", "Saving…"));
		if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
		{
			Bridge->OnCollectionCreateRequested.Broadcast(AssetId, Title);
		}
	}

	FString AssetId;
	TSharedPtr<SScrollBox> Rows;
	TSharedPtr<SEditableTextBox> NewTitle;
	TSharedPtr<STextBlock> MessageText;
};

// ---------------------------------------------------------------------------
// Asset Detail Dialog
// ---------------------------------------------------------------------------

class SBlendkitAssetDetail : public SCompoundWidget
{
public:
	SLATE_BEGIN_ARGS(SBlendkitAssetDetail) {}
		SLATE_ARGUMENT(TSharedPtr<FBlendkitTileItem>, Item)
		SLATE_ARGUMENT(TSharedPtr<SWindow>, ParentWindow)
	SLATE_END_ARGS()

	void Construct(const FArguments& InArgs)
	{
		Item = InArgs._Item;
		ParentWindow = InArgs._ParentWindow;

		// Load the user's collections now, so that their checklist opens at once.
		UBlendkitBridge* CollectionsBridge = UBlendkitBridge::Get();
		if (CollectionsBridge && Item.IsValid())
		{
			CollectionsBridge->OnCollectionsRequested.Broadcast(Item->AssetId);
		}

		TSharedRef<SVerticalBox> InfoBox = SNew(SVerticalBox);

		auto AddRow = [&InfoBox](const FText& Label, const FString& Value, const FSlateColor& Color = FSlateColor::UseForeground())
		{
			if (!Value.IsEmpty())
			{
				InfoBox->AddSlot()
				.AutoHeight()
				.Padding(0.f, 2.f)
				[
					SNew(SHorizontalBox)
					+ SHorizontalBox::Slot()
					.AutoWidth()
					[
						SNew(STextBlock)
						.Text(Label)
						.Font(FCoreStyle::GetDefaultFontStyle("Bold", 9))
						.ColorAndOpacity(FSlateColor(FLinearColor(0.6f, 0.6f, 0.6f)))
					]
					+ SHorizontalBox::Slot()
					.FillWidth(1.f)
					.Padding(8.f, 0.f, 0.f, 0.f)
					[
						SNew(STextBlock)
						.Text(FText::FromString(Value))
						.Font(FCoreStyle::GetDefaultFontStyle("Regular", 9))
						.ColorAndOpacity(Color)
						.AutoWrapText(true)
					]
				];
			}
		};

		const FString PriceText = Item.IsValid() && !Item->Price.IsEmpty() ? Item->Price : TEXT("—");
		const FSlateColor PriceColor = (PriceText == TEXT("FREE")) ? FSlateColor(FLinearColor(0.2f, 0.85f, 0.3f)) : FSlateColor::UseForeground();

		AddRow(LOCTEXT("DetailType", "Type:"), Item.IsValid() ? Item->AssetType.ToUpper() : TEXT(""));
		AddRow(LOCTEXT("DetailAuthor", "Author:"), Item.IsValid() ? Item->AuthorName : TEXT(""));
		AddRow(LOCTEXT("DetailPrice", "Price:"), PriceText, PriceColor);
		AddRow(LOCTEXT("DetailLicense", "License:"), Item.IsValid() ? Item->License : TEXT(""));
		AddRow(LOCTEXT("DetailRating", "Rating:"), Item.IsValid() && !Item->Rating.IsEmpty() ? FString::Printf(TEXT("\u2605 %s"), *Item->Rating) : TEXT(""));
		AddRow(LOCTEXT("DetailDownloads", "Downloads:"), Item.IsValid() ? Item->DownloadCount : TEXT(""));

		const FString Desc = Item.IsValid() && !Item->Description.IsEmpty() ? Item->Description : TEXT("No description provided.");

		ChildSlot
		[
			SNew(SBorder)
			.Padding(16.f)
			.BorderImage(FCoreStyle::Get().GetBrush("ToolPanel.GroupBorder"))
			[
				SNew(SVerticalBox)
				// Title
				+ SVerticalBox::Slot()
				.AutoHeight()
				.Padding(0.f, 0.f, 0.f, 12.f)
				[
					SNew(STextBlock)
					.Text(FText::FromString(Item.IsValid() ? Item->Name : TEXT("Asset Detail")))
					.Font(FCoreStyle::GetDefaultFontStyle("Bold", 14))
					.AutoWrapText(true)
				]
				// Header row: Large thumbnail + Quick info
				+ SVerticalBox::Slot()
				.AutoHeight()
				.Padding(0.f, 0.f, 0.f, 12.f)
				[
					SNew(SHorizontalBox)
					// Thumbnail
					+ SHorizontalBox::Slot()
					.AutoWidth()
					[
						SNew(SBox)
						.WidthOverride(180.f)
						.HeightOverride(180.f)
						[
							SNew(SBorder)
							.BorderBackgroundColor(FLinearColor(0.1f, 0.1f, 0.1f))
							.Padding(2.f)
							[
								SNew(SImage)
								.Image_Lambda([this]() -> const FSlateBrush*
								{
									return (Item.IsValid() && Item->Brush.IsValid()) ? Item->Brush.Get() : nullptr;
								})
							]
						]
					]
					// Info list
					+ SHorizontalBox::Slot()
					.FillWidth(1.f)
					.Padding(16.f, 0.f, 0.f, 0.f)
					[
						InfoBox
					]
				]
				// Description header
				+ SVerticalBox::Slot()
				.AutoHeight()
				.Padding(0.f, 6.f, 0.f, 4.f)
				[
					SNew(STextBlock)
					.Text(LOCTEXT("DescriptionHeading", "Description"))
					.Font(FCoreStyle::GetDefaultFontStyle("Bold", 10))
				]
				// Description box
				+ SVerticalBox::Slot()
				.FillHeight(1.f)
				.Padding(0.f, 0.f, 0.f, 8.f)
				[
					SNew(SBorder)
					.BorderBackgroundColor(FLinearColor(0.08f, 0.08f, 0.08f, 0.8f))
					.Padding(8.f)
					[
						SNew(SScrollBox)
						+ SScrollBox::Slot()
						[
							SNew(STextBlock)
							.Text(FText::FromString(Desc))
							.Font(FCoreStyle::GetDefaultFontStyle("Regular", 9))
							.ColorAndOpacity(FSlateColor(FLinearColor(0.85f, 0.85f, 0.85f)))
							.AutoWrapText(true)
						]
					]
				]
				// Tags
				+ SVerticalBox::Slot()
				.AutoHeight()
				.Padding(0.f, 0.f, 0.f, 12.f)
				[
					SNew(STextBlock)
					.Text(FText::FromString(Item.IsValid() && !Item->Tags.IsEmpty() ? FString::Printf(TEXT("Tags: %s"), *Item->Tags) : TEXT("")))
					.Font(FCoreStyle::GetDefaultFontStyle("Italic", 8))
					.ColorAndOpacity(FSlateColor(FLinearColor(0.6f, 0.6f, 0.6f)))
					.AutoWrapText(true)
				]
				// Action buttons
				+ SVerticalBox::Slot()
				.AutoHeight()
				[
					SNew(SHorizontalBox)
					+ SHorizontalBox::Slot()
					.AutoWidth()
					[
						SNew(SButton)
						.Text_Lambda([this]()
						{
							return (Item.IsValid() && Item->bBookmarked) ? LOCTEXT("DetailRemoveBookmark", "Remove bookmark") : LOCTEXT("DetailAddBookmark", "Add bookmark");
						})
						.OnClicked_Lambda([this]()
						{
							if (Item.IsValid())
							{
								if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
								{
									Bridge->OnBookmarkToggled.Broadcast(Item->AssetId);
								}
								Item->bBookmarked = !Item->bBookmarked;
							}
							return FReply::Handled();
						})
					]
					+ SHorizontalBox::Slot()
					.AutoWidth()
					.Padding(8.f, 0.f, 0.f, 0.f)
					[
						SNew(SComboButton)
						.OnGetMenuContent_Lambda([this]() -> TSharedRef<SWidget>
						{
							return SNew(SBlendkitCollectionPicker).AssetId(Item.IsValid() ? Item->AssetId : FString());
						})
						.ButtonContent()
						[
							SNew(STextBlock)
							.Text(LOCTEXT("DetailAddToCollection", "Add to collection"))
						]
					]
					+ SHorizontalBox::Slot()
					.AutoWidth()
					.Padding(8.f, 0.f, 0.f, 0.f)
					[
						SNew(SButton)
						.Visibility_Lambda([this]()
						{
							return (Item.IsValid() && !Item->AuthorName.IsEmpty()) ? EVisibility::Visible : EVisibility::Collapsed;
						})
						.Text(LOCTEXT("DetailAuthorSearch", "More by Author"))
						.OnClicked_Lambda([this]()
						{
							if (Item.IsValid())
							{
								if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
								{
									const FString Query = Item->AuthorId.IsEmpty() ? Item->AuthorName : FString::Printf(TEXT("author_id:%s"), *Item->AuthorId);
									Bridge->OnSearchRequested.Broadcast(Query, Item->AssetType);
								}
								if (TSharedPtr<SWindow> Win = ParentWindow.Pin())
								{
									Win->RequestDestroyWindow();
								}
							}
							return FReply::Handled();
						})
					]
					+ SHorizontalBox::Slot()
					.FillWidth(1.f)
					[
						SNew(SSpacer)
					]
					+ SHorizontalBox::Slot()
					.AutoWidth()
					.Padding(8.f, 0.f, 0.f, 0.f)
					[
						SNew(SButton)
						.Text(LOCTEXT("DetailOpenWeb", "View on Blendkit.com"))
						.OnClicked_Lambda([this]()
						{
							if (Item.IsValid())
							{
								if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
								{
									Bridge->OnAssetActivated.Broadcast(Item->AssetId);
								}
							}
							return FReply::Handled();
						})
					]
					+ SHorizontalBox::Slot()
					.AutoWidth()
					.Padding(8.f, 0.f, 0.f, 0.f)
					[
						SNew(SButton)
						.Text(LOCTEXT("DetailClose", "Close"))
						.OnClicked_Lambda([this]()
						{
							if (TSharedPtr<SWindow> Win = ParentWindow.Pin())
							{
								Win->RequestDestroyWindow();
							}
							return FReply::Handled();
						})
					]
				]
			]
		];
	}

private:
	TSharedPtr<FBlendkitTileItem> Item;
	TWeakPtr<SWindow> ParentWindow;
};

// ---------------------------------------------------------------------------
// Tile
// ---------------------------------------------------------------------------

class SBlendkitAssetTile : public SCompoundWidget
{
public:
	SLATE_BEGIN_ARGS(SBlendkitAssetTile) {}
		SLATE_ARGUMENT(TSharedPtr<FBlendkitTileItem>, Item)
		SLATE_ARGUMENT_DEFAULT(int32, ThumbnailSize) = DefaultThumbnailSize;
	SLATE_END_ARGS()

	void Construct(const FArguments& InArgs)
	{
		Item = InArgs._Item;
		TileWidth = TileWidthFor(InArgs._ThumbnailSize);
		const float TileHeight = TileHeightFor(InArgs._ThumbnailSize);

		ChildSlot
		[
			SNew(SBox)
			.WidthOverride(TileWidth)
			.HeightOverride(TileHeight)
			.Padding(2.f)
			[
				SNew(SBorder)
				.Padding(3.f)
				.BorderImage(WhiteBrush())
				.BorderBackgroundColor_Lambda([this]()
				{
					return IsHovered() ? Hex(TEXT("2f2f2f")) : Hex(TEXT("252525"));
				})
				[
					SNew(SVerticalBox)
					+ SVerticalBox::Slot()
					.FillHeight(1.f)
					[
						SNew(SOverlay)
						+ SOverlay::Slot()
						[
							SNew(SImage)
							.Image_Lambda([this]() -> const FSlateBrush*
							{
								return (Item.IsValid() && Item->Brush.IsValid()) ? Item->Brush.Get() : nullptr;
							})
						]
						+ SOverlay::Slot()
						.HAlign(HAlign_Left)
						.VAlign(VAlign_Top)
						[
							MakeCollectionCorner()
						]
						+ SOverlay::Slot()
						.HAlign(HAlign_Center)
						.VAlign(VAlign_Bottom)
						.Padding(0.f, 0.f, 0.f, 4.f)
						[
							SNew(SBorder)
							.Visibility_Lambda([this]()
							{
								return (ShowsCollectionCorner() && !Item->Price.IsEmpty()) ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
							})
							.BorderImage(CollectionPriceBrush())
							.Padding(FMargin(6.f, 1.f))
							[
								SNew(STextBlock)
								.Text_Lambda([this]() { return FText::FromString(Item.IsValid() ? Item->Price : FString()); })
								.ColorAndOpacity(FLinearColor::White)
								.Font(FCoreStyle::GetDefaultFontStyle("Bold", 8))
							]
						]
						+ SOverlay::Slot()
						.HAlign(HAlign_Right)
						.VAlign(VAlign_Top)
						.Padding(BadgeMargin)
						[
							SNew(SButton)
							.ButtonStyle(FCoreStyle::Get(), "NoBorder")
							.ContentPadding(0.f)
							// Bookmarked assets always show it, the others only under the mouse.
							.Visibility_Lambda([this]()
							{
								return (!IsCollection() && Item.IsValid() && (Item->bBookmarked || IsHovered())) ? EVisibility::Visible : EVisibility::Collapsed;
							})
							.ToolTipText(LOCTEXT("BookmarkTip", "Toggle bookmark"))
							.OnClicked(this, &SBlendkitAssetTile::OnBookmarkClicked)
							[
								SNew(SBox)
								.WidthOverride(BadgeSizeFor(TileWidth))
								.HeightOverride(BadgeSizeFor(TileWidth))
								[
									SNew(SImage)
									.Image_Lambda([this]()
									{
										return IconBrush((Item.IsValid() && Item->bBookmarked) ? TEXT("bookmark_full.png") : TEXT("bookmark_empty.png"));
									})
								]
							]
						]
						+ SOverlay::Slot()
						.HAlign(HAlign_Right)
						.VAlign(VAlign_Bottom)
						.Padding(BadgeMargin)
						[
							SNew(SBox)
							.WidthOverride(BadgeSizeFor(TileWidth))
							.HeightOverride(BadgeSizeFor(TileWidth))
							.Visibility_Lambda([this]() { return IsLocked() ? EVisibility::HitTestInvisible : EVisibility::Collapsed; })
							[
								SNew(SImage).Image_Lambda([]() { return IconBrush(TEXT("locked.png")); })
							]
						]
					]
					+ SVerticalBox::Slot()
					.AutoHeight()
					.Padding(0.f, 2.f, 0.f, 0.f)
					[
						SNew(STextBlock)
						.Text(FText::FromString(Item.IsValid() ? Item->Name : FString()))
						.ColorAndOpacity(Hex(TEXT("dedede")))
						.Font(FCoreStyle::GetDefaultFontStyle("Regular", 8))
						.Justification(ETextJustify::Center)
						.WrapTextAt(TileWidth - 12.f)
					]
				]
			]
		];
	}

	virtual FReply OnMouseButtonDown(const FGeometry&, const FPointerEvent& Event) override
	{
		if (Event.GetEffectingButton() == EKeys::LeftMouseButton)
		{
			if (IsCollection())
			{
				return FReply::Handled();  // opened on release; collections are not dragged
			}
			bDragged = false;
			if (IsLocked())
			{
				// Not dragged; the release (captured, so anywhere) explains why.
				return FReply::Handled().CaptureMouse(SharedThis(this));
			}
			return FReply::Handled().DetectDrag(SharedThis(this), EKeys::LeftMouseButton);
		}
		if (Event.GetEffectingButton() == EKeys::RightMouseButton)
		{
			return FReply::Handled();
		}
		return FReply::Unhandled();
	}

	virtual FReply OnDragDetected(const FGeometry&, const FPointerEvent&) override
	{
		bDragged = true;
		if (Item.IsValid())
		{
			if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
			{
				Bridge->OnAssetDragStarted.Broadcast(Item->AssetId);
			}
		}
		// Release capture so the level viewport receives the mouse moves and
		// repaints the drag preview while the button is held (the Python
		// DragSession tracks the cursor globally, so it doesn't need capture).
		return FReply::Handled().ReleaseMouseCapture();
	}

	virtual FReply OnMouseButtonDoubleClick(const FGeometry&, const FPointerEvent&) override
	{
		// The first click already opened the collection or placed the asset;
		// the release of this second click must not place it again.
		bIgnoreNextClick = !IsCollection();
		return FReply::Handled();
	}

	virtual FReply OnMouseButtonUp(const FGeometry&, const FPointerEvent& Event) override
	{
		if (IsCollection())
		{
			return OnCollectionMouseUp(Event);
		}
		if (Event.GetEffectingButton() == EKeys::LeftMouseButton && Item.IsValid())
		{
			// A plain click (no drag) places the asset at the world origin, as in Blender.
			if (bIgnoreNextClick || bDragged)
			{
				bIgnoreNextClick = false;
				bDragged = false;
			}
			else if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
			{
				Bridge->OnAssetClicked.Broadcast(Item->AssetId);
			}
			return FReply::Handled().ReleaseMouseCapture();
		}
		if (Event.GetEffectingButton() == EKeys::RightMouseButton && Item.IsValid())
		{
			FMenuBuilder Menu(/*bShouldCloseWindowAfterMenuSelection*/ true, nullptr);
			const FString AssetId = Item->AssetId;
			const bool bBookmarked = Item->bBookmarked;

			Menu.AddMenuEntry(
				LOCTEXT("ViewDetails", "View details…"),
				LOCTEXT("ViewDetailsTip", "Open the asset detail popup with larger preview and information"),
				FSlateIcon(),
				FUIAction(FExecuteAction::CreateSP(this, &SBlendkitAssetTile::OpenDetailWindow)));

			Menu.AddSeparator();

			Menu.AddMenuEntry(
				bBookmarked ? LOCTEXT("RemoveBookmark", "Remove bookmark") : LOCTEXT("AddBookmark", "Add bookmark"),
				FText::GetEmpty(), FSlateIcon(),
				FUIAction(FExecuteAction::CreateLambda([AssetId]()
				{
					if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
					{
						Bridge->OnBookmarkToggled.Broadcast(AssetId);
					}
				})));

			Menu.AddSubMenu(
				LOCTEXT("AddToCollection", "Add to collection"),
				LOCTEXT("AddToCollectionTip", "Add this asset to your collections, or remove it from them"),
				FNewMenuDelegate::CreateLambda([AssetId](FMenuBuilder& SubMenu)
				{
					SubMenu.AddWidget(SNew(SBlendkitCollectionPicker).AssetId(AssetId), FText::GetEmpty(), /*bNoIndent*/ true);
				}));

			if (!Item->AuthorName.IsEmpty())
			{
				const FString AuthorQuery = Item->AuthorId.IsEmpty() ? Item->AuthorName : FString::Printf(TEXT("author_id:%s"), *Item->AuthorId);
				const FString Type = Item->AssetType;
				Menu.AddMenuEntry(
					FText::Format(LOCTEXT("ShowMoreByAuthor", "More by '{0}'"), FText::FromString(Item->AuthorName)),
					LOCTEXT("ShowMoreByAuthorTip", "Search for assets created by this author"),
					FSlateIcon(),
					FUIAction(FExecuteAction::CreateLambda([AuthorQuery, Type]()
					{
						if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
						{
							Bridge->OnSearchRequested.Broadcast(AuthorQuery, Type);
						}
					})));
			}

			Menu.AddMenuEntry(
				LOCTEXT("OpenWebsite", "Open on blendkit.org"),
				FText::GetEmpty(), FSlateIcon(),
				FUIAction(FExecuteAction::CreateLambda([AssetId]()
				{
					if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
					{
						Bridge->OnAssetActivated.Broadcast(AssetId);
					}
				})));

			Menu.AddSeparator();

			const FString AssetName = Item->Name;
			Menu.AddMenuEntry(
				LOCTEXT("CopyName", "Copy name"),
				FText::GetEmpty(), FSlateIcon(),
				FUIAction(FExecuteAction::CreateLambda([AssetName]()
				{
					FPlatformApplicationMisc::ClipboardCopy(*AssetName);
				})));

			Menu.AddMenuEntry(
				LOCTEXT("CopyAssetId", "Copy asset ID"),
				FText::GetEmpty(), FSlateIcon(),
				FUIAction(FExecuteAction::CreateLambda([AssetId]()
				{
					FPlatformApplicationMisc::ClipboardCopy(*AssetId);
				})));

			FWidgetPath WidgetPath;
			FSlateApplication::Get().GeneratePathToWidgetUnchecked(SharedThis(this), WidgetPath);
			FSlateApplication::Get().PushMenu(
				SharedThis(this), WidgetPath, Menu.MakeWidget(),
				Event.GetScreenSpacePosition(),
				FPopupTransitionEffect(FPopupTransitionEffect::ContextMenu));
			return FReply::Handled();
		}
		return FReply::Unhandled();
	}

	bool IsCollection() const
	{
		return Item.IsValid() && Item->AssetType == TEXT("collection");
	}

	/** The current account cannot download the asset. */
	bool IsLocked() const
	{
		return Item.IsValid() && !IsCollection() && !Item->bCanDownload;
	}

	/** As in Blender, the corner shows once the cover is in. */
	bool ShowsCollectionCorner() const
	{
		return IsCollection() && Item->Brush.IsValid();
	}

	static const FSlateBrush* CollectionPriceBrush()
	{
		static const FSlateRoundedBoxBrush Brush(Hex(TEXT("9620d1")), 9.f);
		return &Brush;
	}

	/** The curled top-left corner with the collection's item count on the flap. */
	TSharedRef<SWidget> MakeCollectionCorner()
	{
		const float Side = (TileWidth - 10.f) * CollectionCornerSize;
		const float TextBox = Side * 0.4f;
		return SNew(SBox)
			.WidthOverride(Side)
			.HeightOverride(Side)
			.Visibility_Lambda([this]() { return ShowsCollectionCorner() ? EVisibility::HitTestInvisible : EVisibility::Collapsed; })
			[
				SNew(SOverlay)
				+ SOverlay::Slot()
				[
					SNew(SImage).Image(IconBrush(TEXT("collection_corner.png")))
				]
				+ SOverlay::Slot()
				.HAlign(HAlign_Left)
				.VAlign(VAlign_Top)
				.Padding(Side * CollectionCornerTextX - TextBox / 2.f, Side * CollectionCornerTextY - TextBox / 2.f, 0.f, 0.f)
				[
					SNew(SBox)
					.WidthOverride(TextBox)
					.HeightOverride(TextBox)
					.HAlign(HAlign_Center)
					.VAlign(VAlign_Center)
					[
						SNew(STextBlock)
						.Text_Lambda([this]() { return FText::FromString(FString::FromInt(Item.IsValid() ? Item->ItemCount : 0)); })
						.ColorAndOpacity(FLinearColor::White)
						.Font(FCoreStyle::GetDefaultFontStyle("Bold", 8))
					]
				]
			];
	}

	void OpenCollection()
	{
		if (UBlendkitBridge* Bridge = UBlendkitBridge::Get(); Bridge && Item.IsValid())
		{
			Bridge->SetOpenCollection(Item->AssetId, Item->Name);
		}
	}

	FReply OnCollectionMouseUp(const FPointerEvent& Event)
	{
		if (Event.GetEffectingButton() == EKeys::LeftMouseButton)
		{
			OpenCollection();
			return FReply::Handled();
		}
		if (Event.GetEffectingButton() != EKeys::RightMouseButton)
		{
			return FReply::Unhandled();
		}
		FMenuBuilder Menu(/*bShouldCloseWindowAfterMenuSelection*/ true, nullptr);
		Menu.AddMenuEntry(
			LOCTEXT("OpenCollection", "Open collection"),
			LOCTEXT("OpenCollectionTip", "Show the assets of this collection"),
			FSlateIcon(),
			FUIAction(FExecuteAction::CreateSP(this, &SBlendkitAssetTile::OpenCollection)));
		const FString AssetId = Item->AssetId;
		Menu.AddMenuEntry(
			LOCTEXT("OpenCollectionWebsite", "Open on blendkit.com"),
			FText::GetEmpty(), FSlateIcon(),
			FUIAction(FExecuteAction::CreateLambda([AssetId]()
			{
				if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
				{
					Bridge->OnAssetActivated.Broadcast(AssetId);
				}
			})));
		FWidgetPath WidgetPath;
		FSlateApplication::Get().GeneratePathToWidgetUnchecked(SharedThis(this), WidgetPath);
		FSlateApplication::Get().PushMenu(
			SharedThis(this), WidgetPath, Menu.MakeWidget(),
			Event.GetScreenSpacePosition(),
			FPopupTransitionEffect(FPopupTransitionEffect::ContextMenu));
		return FReply::Handled();
	}

	void OpenDetailWindow()
	{
		if (!Item.IsValid())
		{
			return;
		}

		TSharedRef<SWindow> Window = SNew(SWindow)
			.Title(FText::Format(LOCTEXT("AssetDetailTitle", "Blendkit — {0}"), FText::FromString(Item->Name)))
			.ClientSize(FVector2D(540.f, 520.f))
			.SupportsMaximize(false)
			.SupportsMinimize(false)
			.SizingRule(ESizingRule::UserSized);

		Window->SetContent(
			SNew(SBlendkitAssetDetail)
			.Item(Item)
			.ParentWindow(Window)
		);

		TSharedPtr<SWindow> ParentWindow = FSlateApplication::Get().FindWidgetWindow(SharedThis(this));
		if (ParentWindow.IsValid())
		{
			FSlateApplication::Get().AddWindowAsNativeChild(Window, ParentWindow.ToSharedRef());
		}
		else
		{
			FSlateApplication::Get().AddWindow(Window);
		}
	}

private:
	FReply OnBookmarkClicked()
	{
		if (Item.IsValid())
		{
			if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
			{
				Bridge->OnBookmarkToggled.Broadcast(Item->AssetId);
			}
		}
		return FReply::Handled();
	}

	TSharedPtr<FBlendkitTileItem> Item;
	float TileWidth = TileWidthFor(DefaultThumbnailSize);
	bool bIgnoreNextClick = false;
	bool bDragged = false;
};

// ---------------------------------------------------------------------------
// Asset bar
// ---------------------------------------------------------------------------

void SBlendkitAssetBar::Construct(const FArguments& InArgs)
{
	AssetTypes = {
		MakeShared<FString>(TEXT("model")),
		MakeShared<FString>(TEXT("material")),
		MakeShared<FString>(TEXT("scene")),
		MakeShared<FString>(TEXT("hdr")),
		MakeShared<FString>(TEXT("printable")),
		MakeShared<FString>(TEXT("collection")),
	};
	CurrentType = AssetTypes[0];
	SearchOrders = {
		MakeShared<FSearchOrder>(TEXT(""), LOCTEXT("OrderDefault", "Default")),
		MakeShared<FSearchOrder>(TEXT("-created"), LOCTEXT("OrderNewest", "Newest")),
		MakeShared<FSearchOrder>(TEXT("created"), LOCTEXT("OrderOldest", "Oldest")),
		MakeShared<FSearchOrder>(TEXT("-bookmarks"), LOCTEXT("OrderMostBookmarks", "Bookmarks: High to Low")),
		MakeShared<FSearchOrder>(TEXT("bookmarks"), LOCTEXT("OrderLeastBookmarks", "Bookmarks: Low to High")),
		MakeShared<FSearchOrder>(TEXT("-score"), LOCTEXT("OrderHighestScore", "Score: High to Low")),
		MakeShared<FSearchOrder>(TEXT("score"), LOCTEXT("OrderLowestScore", "Score: Low to High")),
		MakeShared<FSearchOrder>(TEXT("-working_hours"), LOCTEXT("OrderMostComplex", "Complexity: High to Low")),
		MakeShared<FSearchOrder>(TEXT("working_hours"), LOCTEXT("OrderLeastComplex", "Complexity: Low to High")),
		MakeShared<FSearchOrder>(TEXT("-quality"), LOCTEXT("OrderHighestQuality", "Quality: High to Low")),
		MakeShared<FSearchOrder>(TEXT("quality"), LOCTEXT("OrderLowestQuality", "Quality: Low to High")),
	};
	CurrentOrder = SearchOrders[0];
	if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
	{
		for (const TSharedPtr<FSearchOrder>& Order : SearchOrders)
		{
			if (Order->Key == Bridge->SearchOrder)
			{
				CurrentOrder = Order;
				break;
			}
		}
	}

	const FString LogoPath = IPluginManager::Get().FindPlugin(TEXT("Blendkit")).IsValid()
		? FPaths::Combine(IPluginManager::Get().FindPlugin(TEXT("Blendkit"))->GetContentDir(), TEXT("Python/bk_unreal/data/icons/blendkit_logo.png"))
		: FString();
	LogoBrush = LogoPath.IsEmpty() ? nullptr : MakeImageBrush(LogoPath);

	TSharedRef<SHorizontalBox> Pills = SNew(SHorizontalBox);
	for (const TSharedPtr<FString>& Type : AssetTypes)
	{
		Pills->AddSlot()
		.AutoWidth()
		.Padding(0.f, 0.f, 4.f, 0.f)
		[
			SNew(SButton)
			.ButtonStyle(FCoreStyle::Get(), "NoBorder")
			.Cursor(EMouseCursor::Hand)
			.OnClicked_Lambda([this, Type]()
			{
				if (Type != CurrentType)
				{
					CurrentType = Type;
					if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
					{
						// Leaving or entering the Collections tab starts at its list.
						Bridge->OpenCollectionId.Empty();
						Bridge->OpenCollectionName.Empty();
					}
					TriggerSearch();
				}
				return FReply::Handled();
			})
			[
				SNew(SBox)
				.HeightOverride(22.f)
				[
					SNew(SBorder)
					.BorderImage_Lambda([this, Type]() { return PillBrush(Type == CurrentType); })
					.Padding(FMargin(8.f, 0.f))
					.VAlign(VAlign_Center)
					[
						SNew(STextBlock)
						.Text(AssetTypeLabel(*Type))
						.Font(FCoreStyle::GetDefaultFontStyle("Regular", 8))
						.ColorAndOpacity_Lambda([this, Type]()
						{
							return FSlateColor(Type == CurrentType ? FLinearColor::White : Hex(TEXT("aaaaaa")));
						})
					]
				]
			]
		];
	}

	ChildSlot
	[
		SNew(SVerticalBox)
		// Brand header: logo, name, account and settings.
		+ SVerticalBox::Slot()
		.AutoHeight()
		[
			SNew(SBox)
			.HeightOverride(36.f)
			[
				SNew(SBorder)
				.BorderImage(WhiteBrush())
				.BorderBackgroundColor(Hex(TEXT("2a6bd6")))
				.Padding(FMargin(10.f, 4.f))
				.VAlign(VAlign_Center)
				[
					SNew(SHorizontalBox)
					+ SHorizontalBox::Slot()
					.AutoWidth()
					.VAlign(VAlign_Center)
					.Padding(0.f, 0.f, 8.f, 0.f)
					[
						SNew(SBox)
						.WidthOverride(24.f)
						.HeightOverride(24.f)
						[
							SNew(SImage)
							.Image_Lambda([this]() -> const FSlateBrush* { return LogoBrush.Get(); })
						]
					]
					+ SHorizontalBox::Slot()
					.AutoWidth()
					.VAlign(VAlign_Center)
					[
						SNew(STextBlock)
						.Text(LOCTEXT("BrandName", "Blendkit"))
						.Font(FCoreStyle::GetDefaultFontStyle("Bold", 10))
						.ColorAndOpacity(FLinearColor::White)
					]
					+ SHorizontalBox::Slot()
					.FillWidth(1.f)
					[
						SNew(SSpacer)
					]
					+ SHorizontalBox::Slot()
					.AutoWidth()
					.VAlign(VAlign_Center)
					.Padding(0.f, 0.f, 8.f, 0.f)
					[
						SNew(SButton)
						.ButtonStyle(FCoreStyle::Get(), "NoBorder")
						.Cursor(EMouseCursor::Hand)
						.ToolTipText(LOCTEXT("AccountTip", "Log in or manage the account in Blendkit settings"))
						.OnClicked_Lambda([this]() { OpenSettings(); return FReply::Handled(); })
						[
							SNew(STextBlock)
							.ColorAndOpacity(FLinearColor::White)
							.Text_Lambda([]()
							{
								const UBlendkitBridge* Bridge = UBlendkitBridge::Get();
								if (Bridge && Bridge->GetSettings().bLoginPending)
								{
									return LOCTEXT("AccountPending", "Logging in\u2026");
								}
								return Bridge && Bridge->GetSettings().bLoggedIn
									? LOCTEXT("AccountLoggedIn", "Logged in")
									: LOCTEXT("AccountLogIn", "Log in");
							})
						]
					]
					+ SHorizontalBox::Slot()
					.AutoWidth()
					.VAlign(VAlign_Center)
					[
						SNew(SButton)
						.ButtonStyle(FCoreStyle::Get(), "NoBorder")
						.Cursor(EMouseCursor::Hand)
						.ToolTipText(LOCTEXT("SettingsTip", "Open Blendkit settings"))
						.OnClicked_Lambda([this]() { OpenSettings(); return FReply::Handled(); })
						[
							SNew(STextBlock)
							.Text(FText::FromString(TEXT("\u2699")))
							.Font(FCoreStyle::GetDefaultFontStyle("Regular", 13))
							.ColorAndOpacity(FLinearColor::White)
						]
					]
				]
			]
		]
		// Search row.
		+ SVerticalBox::Slot()
		.AutoHeight()
		.Padding(6.f, 6.f, 6.f, 4.f)
		[
			SNew(SHorizontalBox)
			+ SHorizontalBox::Slot()
			.FillWidth(1.f)
			.VAlign(VAlign_Center)
			[
				SAssignNew(SearchBox, SSearchBox)
				.HintText(LOCTEXT("SearchHint", "Search Blendkit assets\u2026"))
				.OnTextCommitted(this, &SBlendkitAssetBar::OnSearchCommitted)
				.OnSearchGlassClicked_Lambda([this]() { TriggerSearch(); return FReply::Handled(); })
			]
			+ SHorizontalBox::Slot()
			.AutoWidth()
			.VAlign(VAlign_Center)
			.Padding(4.f, 0.f, 0.f, 0.f)
			[
				SNew(SButton)
				.Text(LOCTEXT("SearchButton", "Search"))
				.OnClicked_Lambda([this]() { TriggerSearch(); return FReply::Handled(); })
			]
		]
		// Asset-type pills.
		+ SVerticalBox::Slot()
		.AutoHeight()
		.Padding(6.f, 0.f, 6.f, 4.f)
		[
			Pills
		]
		// Filters (collapsible, same set as the Maya plugin).
		+ SVerticalBox::Slot()
		.AutoHeight()
		[
			MakeFiltersPanel()
		]
		// Order row.
		+ SVerticalBox::Slot()
		.AutoHeight()
		.Padding(8.f, 4.f)
		[
			SNew(SHorizontalBox)
			+ SHorizontalBox::Slot()
			.AutoWidth()
			.VAlign(VAlign_Center)
			.Padding(0.f, 0.f, 6.f, 0.f)
			[
				SNew(STextBlock)
				.Text(LOCTEXT("OrderLabel", "Order"))
			]
			+ SHorizontalBox::Slot()
			.FillWidth(1.f)
			[
				SNew(SComboBox<TSharedPtr<FSearchOrder>>)
				.OptionsSource(&SearchOrders)
				.InitiallySelectedItem(CurrentOrder)
				.ToolTipText(LOCTEXT("OrderTip", "Search result order. Default uses relevance for keywords and recent uploads otherwise."))
				.OnGenerateWidget_Lambda([](TSharedPtr<FSearchOrder> Order)
				{
					return SNew(STextBlock).Text(Order->Value);
				})
				.OnSelectionChanged_Lambda([this](TSharedPtr<FSearchOrder> Order, ESelectInfo::Type)
				{
					if (Order.IsValid() && Order != CurrentOrder)
					{
						CurrentOrder = Order;
						if (TileView.IsValid())
						{
							TileView->ScrollToTop();
						}
						TriggerSearch();
					}
				})
				[
					SNew(STextBlock)
					.Text_Lambda([this]() { return CurrentOrder->Value; })
					.Clipping(EWidgetClipping::ClipToBounds)
				]
			]
		]
		// Separator.
		+ SVerticalBox::Slot()
		.AutoHeight()
		[
			SNew(SBox)
			.HeightOverride(1.f)
			[
				SNew(SBorder)
				.BorderImage(WhiteBrush())
				.BorderBackgroundColor(Hex(TEXT("333333")))
			]
		]
		// Open collection: its name and the way back to the list.
		+ SVerticalBox::Slot()
		.AutoHeight()
		.Padding(6.f, 4.f, 6.f, 0.f)
		[
			SNew(SHorizontalBox)
			.Visibility_Lambda([]()
			{
				const UBlendkitBridge* Bridge = UBlendkitBridge::Get();
				return Bridge && !Bridge->OpenCollectionId.IsEmpty() ? EVisibility::Visible : EVisibility::Collapsed;
			})
			+ SHorizontalBox::Slot()
			.AutoWidth()
			.VAlign(VAlign_Center)
			[
				SNew(SButton)
				.Text(LOCTEXT("BackToCollections", "\u25C0 Collections"))
				.ToolTipText(LOCTEXT("BackToCollectionsTip", "Back to the list of collections"))
				.OnClicked_Lambda([]()
				{
					if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
					{
						Bridge->SetOpenCollection(FString(), FString());
					}
					return FReply::Handled();
				})
			]
			+ SHorizontalBox::Slot()
			.FillWidth(1.f)
			.VAlign(VAlign_Center)
			.Padding(8.f, 0.f, 0.f, 0.f)
			[
				SNew(STextBlock)
				.Font(FCoreStyle::GetDefaultFontStyle("Bold", 9))
				.ColorAndOpacity(Hex(TEXT("dedede")))
				.Text_Lambda([]()
				{
					const UBlendkitBridge* Bridge = UBlendkitBridge::Get();
					return FText::FromString(Bridge ? Bridge->OpenCollectionName : FString());
				})
			]
		]
		// Status line.
		+ SVerticalBox::Slot()
		.AutoHeight()
		.Padding(8.f, 4.f)
		[
			SAssignNew(StatusText, STextBlock)
			.Text(FText::GetEmpty())
			.ColorAndOpacity(Hex(TEXT("888888")))
			.Font(FCoreStyle::GetDefaultFontStyle("Regular", 8))
		]
		// Grid.
		+ SVerticalBox::Slot()
		.FillHeight(1.f)
		[
			SNew(SBorder)
			.BorderImage(WhiteBrush())
			.BorderBackgroundColor(Hex(TEXT("1e1e1e")))
			.Padding(4.f)
			[
			SAssignNew(TileView, STileView<TSharedPtr<FBlendkitTileItem>>)
			.ListItemsSource(&Items)
			.OnGenerateTile(this, &SBlendkitAssetBar::OnGenerateTile)
			.OnTileViewScrolled(this, &SBlendkitAssetBar::OnListScrolled)
			.ItemWidth_Lambda([this] { return TileWidthFor(ThumbnailSize); })
			.ItemHeight_Lambda([this] { return TileHeightFor(ThumbnailSize); })
			.SelectionMode(ESelectionMode::None)
			]
		]
	];

	if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
	{
		ResultsHandle = Bridge->OnResultsChanged.AddSP(this, &SBlendkitAssetBar::RebuildItems);
		ThumbHandle = Bridge->OnThumbnailChanged.AddSP(this, &SBlendkitAssetBar::OnThumbnailChanged);
		StatusHandle = Bridge->OnStatusChanged.AddSP(this, &SBlendkitAssetBar::OnStatusChanged);
		CollectionHandle = Bridge->OnCollectionChanged.AddSP(this, &SBlendkitAssetBar::OnCollectionChanged);
		SettingsHandle = Bridge->OnSettingsChanged.AddSP(this, &SBlendkitAssetBar::OnSettingsChanged);
		ThumbnailSize = Bridge->GetSettings().ThumbnailSize;
		RebuildItems();
		OnStatusChanged(Bridge->GetStatus());
	}
}

TSharedRef<SWidget> SBlendkitAssetBar::MakeFilterCheck(const FText& Label, bool* Value, const FText& Tip)
{
	return SNew(SCheckBox)
		.ToolTipText(Tip)
		.IsChecked_Lambda([Value]() { return *Value ? ECheckBoxState::Checked : ECheckBoxState::Unchecked; })
		.OnCheckStateChanged_Lambda([this, Value](ECheckBoxState State)
		{
			*Value = State == ECheckBoxState::Checked;
			TriggerSearch();
		})
		[
			SNew(STextBlock).Text(Label)
		];
}

TSharedRef<SWidget> SBlendkitAssetBar::MakeFilterRange(bool* Enabled, int32* Min, int32* Max, int32 Lo, int32 Hi, int32 Step, const FText& Suffix)
{
	auto Spin = [this, Enabled, Lo, Hi, Step](int32* Value)
	{
		return SNew(SBox)
			.WidthOverride(84.f)
			[
				SNew(SSpinBox<int32>)
				.MinValue(Lo)
				.MaxValue(Hi)
				.Delta(Step)
				.IsEnabled_Lambda([Enabled]() { return *Enabled; })
				.Value_Lambda([Value]() { return *Value; })
				.OnValueChanged_Lambda([Value](int32 In) { *Value = In; })
				.OnValueCommitted_Lambda([this, Value](int32 In, ETextCommit::Type)
				{
					*Value = In;
					TriggerSearch();
				})
			];
	};
	return SNew(SHorizontalBox)
		+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(20.f, 0.f, 4.f, 0.f)
		[
			SNew(STextBlock).Text(LOCTEXT("FilterMin", "Min"))
		]
		+ SHorizontalBox::Slot().AutoWidth()
		[
			Spin(Min)
		]
		+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.f, 0.f, 4.f, 0.f)
		[
			SNew(STextBlock).Text(LOCTEXT("FilterMax", "Max"))
		]
		+ SHorizontalBox::Slot().AutoWidth()
		[
			Spin(Max)
		]
		+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(4.f, 0.f)
		[
			SNew(STextBlock).Text(Suffix)
		];
}

TSharedRef<SWidget> SBlendkitAssetBar::MakeFilterCombo(const FText& Label, TArray<TSharedPtr<FSearchOrder>>* Options, FString* Value)
{
	auto Current = [Options, Value]() -> TSharedPtr<FSearchOrder>
	{
		for (const TSharedPtr<FSearchOrder>& Option : *Options)
		{
			if (Option->Key == *Value)
			{
				return Option;
			}
		}
		return (*Options)[0];
	};
	return SNew(SHorizontalBox)
		+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0.f, 0.f, 6.f, 0.f)
		[
			SNew(STextBlock).Text(Label)
		]
		+ SHorizontalBox::Slot().AutoWidth()
		[
			SNew(SBox)
			.WidthOverride(130.f)
			[
				SNew(SComboBox<TSharedPtr<FSearchOrder>>)
				.OptionsSource(Options)
				.InitiallySelectedItem(Current())
				.OnGenerateWidget_Lambda([](TSharedPtr<FSearchOrder> Option)
				{
					return SNew(STextBlock).Text(Option->Value);
				})
				.OnSelectionChanged_Lambda([this, Value](TSharedPtr<FSearchOrder> Option, ESelectInfo::Type)
				{
					if (Option.IsValid() && Option->Key != *Value)
					{
						*Value = Option->Key;
						TriggerSearch();
					}
				})
				[
					SNew(STextBlock).Text_Lambda([Current]() { return Current()->Value; })
				]
			]
		];
}

FText SBlendkitAssetBar::GetFiltersHeader() const
{
	const UBlendkitBridge* Bridge = UBlendkitBridge::Get();
	if (!Bridge)
	{
		return LOCTEXT("Filters", "Filters");
	}
	const FBlendkitSearchFilters& F = Bridge->SearchFilters;
	const int32 Active = int32(F.bFreeOnly) + int32(F.bMyAssetsOnly) + int32(F.bBookmarkedOnly) + int32(F.QualityLimit > 0)
		+ int32(F.License != TEXT("ANY")) + int32(F.bAnimatedOnly) + int32(F.bTextureResolution) + int32(F.bPolyCount)
		+ int32(F.bFileSize) + int32(F.Style != TEXT("ANY")) + int32(F.Condition != TEXT("UNSPECIFIED")) + int32(F.bDesignYear)
		+ int32(F.bGeometryNodes);
	return Active > 0
		? FText::Format(LOCTEXT("FiltersActive", "Filters ({0} active)"), FText::AsNumber(Active))
		: LOCTEXT("Filters", "Filters");
}

TSharedRef<SWidget> SBlendkitAssetBar::MakeFiltersPanel()
{
	UBlendkitBridge* Bridge = UBlendkitBridge::Get();
	if (!Bridge)
	{
		return SNullWidget::NullWidget;
	}
	FBlendkitSearchFilters& F = Bridge->SearchFilters;

	LicenseOptions = {
		MakeShared<FSearchOrder>(TEXT("ANY"), LOCTEXT("LicenseAny", "Any")),
		MakeShared<FSearchOrder>(TEXT("FREE"), LOCTEXT("LicenseFree", "Free")),
		MakeShared<FSearchOrder>(TEXT("ROYALTY_FREE"), LOCTEXT("LicenseRoyaltyFree", "Royalty Free")),
		MakeShared<FSearchOrder>(TEXT("FULL"), LOCTEXT("LicenseFull", "Full")),
		MakeShared<FSearchOrder>(TEXT("USAGE_RIGHTS"), LOCTEXT("LicenseUsageRights", "Usage Rights")),
	};
	StyleOptions = {
		MakeShared<FSearchOrder>(TEXT("ANY"), LOCTEXT("StyleAny", "Any")),
		MakeShared<FSearchOrder>(TEXT("REALISTIC"), LOCTEXT("StyleRealistic", "Realistic")),
		MakeShared<FSearchOrder>(TEXT("PAINTERLY"), LOCTEXT("StylePainterly", "Painterly")),
		MakeShared<FSearchOrder>(TEXT("LOWPOLY"), LOCTEXT("StyleLowpoly", "Lowpoly")),
		MakeShared<FSearchOrder>(TEXT("ANIME"), LOCTEXT("StyleAnime", "Anime")),
		MakeShared<FSearchOrder>(TEXT("2D_VECTOR"), LOCTEXT("Style2DVector", "2D Vector")),
		MakeShared<FSearchOrder>(TEXT("3D_GRAPHICS"), LOCTEXT("Style3DGraphics", "3D Graphics")),
		MakeShared<FSearchOrder>(TEXT("OTHER"), LOCTEXT("StyleOther", "Other")),
	};
	ConditionOptions = {
		MakeShared<FSearchOrder>(TEXT("UNSPECIFIED"), LOCTEXT("ConditionAny", "Any")),
		MakeShared<FSearchOrder>(TEXT("NEW"), LOCTEXT("ConditionNew", "New")),
		MakeShared<FSearchOrder>(TEXT("USED"), LOCTEXT("ConditionUsed", "Used")),
		MakeShared<FSearchOrder>(TEXT("OLD"), LOCTEXT("ConditionOld", "Old")),
		MakeShared<FSearchOrder>(TEXT("DESOLATE"), LOCTEXT("ConditionDesolate", "Desolate")),
	};

	// Model-only filters are hidden for other asset types (the server ignores them there).
	auto ModelOnly = [this]()
	{
		return CurrentType.IsValid() && *CurrentType == TEXT("model") ? EVisibility::Visible : EVisibility::Collapsed;
	};
	auto Row = [](const TSharedRef<SWidget>& Widget)
	{
		return SNew(SBox).Padding(FMargin(0.f, 2.f))[Widget];
	};

	return SNew(SExpandableArea)
		.InitiallyCollapsed(true)
		.BorderImage(WhiteBrush())
		.BorderBackgroundColor(Hex(TEXT("334066")))
		.BodyBorderImage(WhiteBrush())
		.BodyBorderBackgroundColor(Hex(TEXT("252525")))
		.HeaderPadding(FMargin(6.f, 3.f))
		.Padding(FMargin(12.f, 6.f, 12.f, 8.f))
		.HeaderContent()
		[
			SNew(STextBlock)
			.Text_Lambda([this]() { return GetFiltersHeader(); })
			.ColorAndOpacity(Hex(TEXT("c8d0e0")))
			.Font(FCoreStyle::GetDefaultFontStyle("Regular", 8))
		]
		.BodyContent()
		[
			SNew(SVerticalBox)
			+ SVerticalBox::Slot().AutoHeight()[Row(MakeFilterCheck(LOCTEXT("FreeOnly", "Free assets only"), &F.bFreeOnly))]
			+ SVerticalBox::Slot().AutoHeight()[Row(MakeFilterCheck(LOCTEXT("MyAssetsOnly", "My assets only"), &F.bMyAssetsOnly,
				LOCTEXT("MyAssetsOnlyTip", "Only assets uploaded by the logged-in account, including unvalidated ones")))]
			+ SVerticalBox::Slot().AutoHeight()[Row(MakeFilterCheck(LOCTEXT("BookmarkedOnly", "Bookmarked only"), &F.bBookmarkedOnly))]
			+ SVerticalBox::Slot().AutoHeight()
			[
				Row(SNew(SHorizontalBox)
				+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0.f, 0.f, 6.f, 0.f)
				[
					SNew(STextBlock).Text(LOCTEXT("MinQuality", "Minimum quality"))
				]
				+ SHorizontalBox::Slot().AutoWidth()
				[
					SNew(SBox).WidthOverride(60.f)
					[
						SNew(SSpinBox<int32>)
						.MinValue(0)
						.MaxValue(10)
						.ToolTipText(LOCTEXT("MinQualityTip", "0 = no limit"))
						.Value_Lambda([&F]() { return F.QualityLimit; })
						.OnValueChanged_Lambda([&F](int32 In) { F.QualityLimit = In; })
						.OnValueCommitted_Lambda([this, &F](int32 In, ETextCommit::Type)
						{
							F.QualityLimit = In;
							TriggerSearch();
						})
					]
				])
			]
			+ SVerticalBox::Slot().AutoHeight()[Row(MakeFilterCombo(LOCTEXT("License", "License"), &LicenseOptions, &F.License))]
			+ SVerticalBox::Slot().AutoHeight()[Row(MakeFilterCheck(LOCTEXT("AnimatedOnly", "Animated assets only"), &F.bAnimatedOnly))]
			+ SVerticalBox::Slot().AutoHeight()[Row(MakeFilterCheck(LOCTEXT("TexRes", "Limit texture resolution"), &F.bTextureResolution))]
			+ SVerticalBox::Slot().AutoHeight()[Row(MakeFilterRange(&F.bTextureResolution, &F.TextureResolutionMin, &F.TextureResolutionMax, 64, 16384, 256, LOCTEXT("Px", "px")))]
			+ SVerticalBox::Slot().AutoHeight()[Row(MakeFilterCheck(LOCTEXT("FileSize", "Limit file size"), &F.bFileSize))]
			+ SVerticalBox::Slot().AutoHeight()[Row(MakeFilterRange(&F.bFileSize, &F.FileSizeMin, &F.FileSizeMax, 0, 10000, 10, LOCTEXT("MB", "MB")))]
			+ SVerticalBox::Slot().AutoHeight()
			[
				SNew(SVerticalBox)
				.Visibility_Lambda(ModelOnly)
				+ SVerticalBox::Slot().AutoHeight()[Row(MakeFilterCheck(LOCTEXT("PolyCount", "Limit polygon count"), &F.bPolyCount))]
				+ SVerticalBox::Slot().AutoHeight()[Row(MakeFilterRange(&F.bPolyCount, &F.PolyCountMinK, &F.PolyCountMaxK, 0, 100000, 10, LOCTEXT("KFaces", "k faces")))]
				+ SVerticalBox::Slot().AutoHeight()[Row(MakeFilterCombo(LOCTEXT("Style", "Style"), &StyleOptions, &F.Style))]
				+ SVerticalBox::Slot().AutoHeight()[Row(MakeFilterCombo(LOCTEXT("Condition", "Condition"), &ConditionOptions, &F.Condition))]
				+ SVerticalBox::Slot().AutoHeight()[Row(MakeFilterCheck(LOCTEXT("DesignYear", "Limit design year"), &F.bDesignYear))]
				+ SVerticalBox::Slot().AutoHeight()[Row(MakeFilterRange(&F.bDesignYear, &F.DesignYearMin, &F.DesignYearMax, 1800, 2100, 1, FText::GetEmpty()))]
				+ SVerticalBox::Slot().AutoHeight()[Row(MakeFilterCheck(LOCTEXT("GeoNodes", "Geometry nodes only"), &F.bGeometryNodes))]
			]
		];
}

SBlendkitAssetBar::~SBlendkitAssetBar()
{
	if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
	{
		Bridge->OnResultsChanged.Remove(ResultsHandle);
		Bridge->OnThumbnailChanged.Remove(ThumbHandle);
		Bridge->OnStatusChanged.Remove(StatusHandle);
		Bridge->OnCollectionChanged.Remove(CollectionHandle);
		Bridge->OnSettingsChanged.Remove(SettingsHandle);
	}
}

void SBlendkitAssetBar::OnSettingsChanged()
{
	const UBlendkitBridge* Bridge = UBlendkitBridge::Get();
	if (Bridge && Bridge->GetSettings().ThumbnailSize != ThumbnailSize)
	{
		ThumbnailSize = Bridge->GetSettings().ThumbnailSize;
		if (TileView.IsValid())
		{
			TileView->RebuildList();  // tiles take their size when generated
		}
	}
}

void SBlendkitAssetBar::Tick(const FGeometry& AllottedGeometry, const double InCurrentTime, const float InDeltaTime)
{
	SCompoundWidget::Tick(AllottedGeometry, InCurrentTime, InDeltaTime);

	// A DPI/layout scale change (e.g. maximize/restore on macOS) leaves the
	// STileView measuring items at the old scale until something re-lays it
	// out; refresh it ourselves so we don't need a manual window resize.
	const float Scale = AllottedGeometry.Scale;
	if (!FMath::IsNearlyEqual(Scale, LastLayoutScale))
	{
		LastLayoutScale = Scale;
		if (TileView.IsValid())
		{
			TileView->RequestListRefresh();
		}
	}
}

void SBlendkitAssetBar::RebuildItems()
{
	// Reuse existing tiles by asset id so appended pages keep already-decoded
	// thumbnails and the scroll position is preserved.
	TMap<FString, TSharedPtr<FBlendkitTileItem>> Existing;
	for (const TSharedPtr<FBlendkitTileItem>& Tile : Items)
	{
		if (Tile.IsValid())
		{
			Existing.Add(Tile->AssetId, Tile);
		}
	}

	Items.Reset();

	UBlendkitBridge* Bridge = UBlendkitBridge::Get();
	if (Bridge)
	{
		for (const FBlendkitAssetItem& Src : Bridge->GetResults())
		{
			TSharedPtr<FBlendkitTileItem> Tile = Existing.FindRef(Src.AssetId);
			if (!Tile.IsValid())
			{
				Tile = MakeShared<FBlendkitTileItem>();
				Tile->AssetId = Src.AssetId;
				Tile->AssetType = Src.AssetType;
				Tile->ThumbnailPath = Src.ThumbnailPath;
				Tile->Brush = MakeImageBrush(Src.ThumbnailPath);
			}
			// Refresh the mutable fields either way.
			Tile->Name = Src.Name;
			Tile->bCanDownload = Src.bCanDownload;
			Tile->bBookmarked = Src.bBookmarked;
			Tile->Description = Src.Description;
			Tile->AuthorName = Src.AuthorName;
			Tile->AuthorId = Src.AuthorId;
			Tile->License = Src.License;
			Tile->Price = Src.Price;
			Tile->Rating = Src.Rating;
			Tile->DownloadCount = Src.DownloadCount;
			Tile->Tags = Src.Tags;
			Tile->ItemCount = Src.ItemCount;
			if (!Tile->Brush.IsValid() && !Src.ThumbnailPath.IsEmpty())
			{
				Tile->ThumbnailPath = Src.ThumbnailPath;
				Tile->Brush = MakeImageBrush(Src.ThumbnailPath);
			}
			Items.Add(Tile);
		}
	}

	if (TileView.IsValid())
	{
		TileView->RequestListRefresh();
	}
}

void SBlendkitAssetBar::OnListScrolled(double /*ScrollOffset*/)
{
	if (!TileView.IsValid() || Items.Num() == 0)
	{
		return;
	}
	// Y component is the normalized distance still scrollable below the view.
	if (TileView->GetScrollDistanceRemaining().Y <= 0.15f)
	{
		if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
		{
			Bridge->OnLoadMoreRequested.Broadcast();
		}
	}
}

void SBlendkitAssetBar::OnThumbnailChanged(const FString& AssetId, const FString& Path)
{
	for (TSharedPtr<FBlendkitTileItem>& Tile : Items)
	{
		if (Tile.IsValid() && Tile->AssetId == AssetId)
		{
			Tile->ThumbnailPath = Path;
			Tile->Brush = MakeImageBrush(Path);
			break;
		}
	}
	if (TileView.IsValid())
	{
		TileView->RequestListRefresh();
	}
}

void SBlendkitAssetBar::OnStatusChanged(const FString& Text)
{
	if (StatusText.IsValid())
	{
		StatusText->SetText(FText::FromString(Text));
	}
}

void SBlendkitAssetBar::OnCollectionChanged()
{
	// Opening a collection (or going back to the list) starts a fresh search.
	if (SearchBox.IsValid())
	{
		SearchBox->SetText(FText::GetEmpty());
	}
	if (TileView.IsValid())
	{
		TileView->ScrollToTop();
	}
	TriggerSearch();
}

void SBlendkitAssetBar::OpenSettings()
{
	FGlobalTabmanager::Get()->TryInvokeTab(FTabId(FName(TEXT("BlendkitSettings"))));
}

TSharedRef<ITableRow> SBlendkitAssetBar::OnGenerateTile(TSharedPtr<FBlendkitTileItem> Item, const TSharedRef<STableViewBase>& Owner)
{
	return SNew(STableRow<TSharedPtr<FBlendkitTileItem>>, Owner)
		.Padding(0.f)
		[
			SNew(SBlendkitAssetTile).Item(Item).ThumbnailSize(ThumbnailSize)
		];
}

void SBlendkitAssetBar::OnSearchCommitted(const FText& Text, ETextCommit::Type CommitType)
{
	if (CommitType == ETextCommit::OnEnter)
	{
		TriggerSearch();
	}
}

void SBlendkitAssetBar::TriggerSearch()
{
	if (UBlendkitBridge* Bridge = UBlendkitBridge::Get())
	{
		const FString Query = SearchBox.IsValid() ? SearchBox->GetText().ToString() : FString();
		const FString Type = CurrentType.IsValid() ? *CurrentType : FString(TEXT("model"));
		Bridge->SearchOrder = CurrentOrder.IsValid() ? CurrentOrder->Key : FString();
		Bridge->OnSearchRequested.Broadcast(Query, Type);
	}
}

#undef LOCTEXT_NAMESPACE
